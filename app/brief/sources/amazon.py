"""Morning brief: read-only Amazon sections. Each returns the exact shape `app.brief.rules` reads.

The 30-day orders report is the expensive call, so it is downloaded once (`orders_rows`) and handed to
`asins`, `stock` and `returns` through their ``rows`` argument.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone

from app import ist
from app.brief.sp_reports import fetch_report
from app.config import get_settings
from app.shipment import spapi

ORDERS_REPORT = "GET_FLAT_FILE_ALL_ORDERS_DATA_BY_ORDER_DATE_GENERAL"
TRAFFIC_REPORT = "GET_SALES_AND_TRAFFIC_REPORT"
RETURNS_REPORT = "GET_FBA_FULFILLMENT_CUSTOMER_RETURNS_DATA"
FEEDBACK_REPORT = "GET_SELLER_FEEDBACK_DATA"
HEALTH_REPORT = "GET_V2_SELLER_PERFORMANCE_REPORT"
SUPPRESSED_REPORT = "GET_MERCHANTS_LISTINGS_FYP_REPORT"
INBOUND_STATUSES = "WORKING,SHIPPED,RECEIVING,IN_TRANSIT,DELIVERED,CHECKED_IN,ERROR"


def _market() -> str:
    return get_settings().sp_api_marketplace_id


def _ist_day(ts: str) -> str:
    return ist.to_ist(datetime.fromisoformat(ts.replace("Z", "+00:00"))).date().isoformat()


# ─── sales ───────────────────────────────────────────────────────────────────


async def sales(*, client, today: date, sleep=asyncio.sleep) -> dict:
    start = today - timedelta(days=29)
    params = {"marketplaceIds": _market(), "granularity": "Day", "granularityTimeZone": "Asia/Kolkata",
              "interval": f"{start.isoformat()}T00:00:00+05:30--{today.isoformat()}T00:00:00+05:30"}
    body = await spapi._get("/sales/v1/orderMetrics", params, client=client)
    days = [{"date": m["interval"][:10], "revenue": float((m.get("totalSales") or {}).get("amount") or 0),
             "units": int(m.get("unitCount") or 0), "orders": int(m.get("orderCount") or 0)}
            for m in body.get("payload") or []]
    return {"days": sorted(days, key=lambda d: d["date"])}


# ─── orders report helpers ───────────────────────────────────────────────────


async def orders_rows(*, client, today: date, sleep=asyncio.sleep) -> list[dict]:
    return await fetch_report(ORDERS_REPORT, today - timedelta(days=30), today - timedelta(days=1),
                              client=client, sleep=sleep)


def _live(rows):
    for r in rows:
        if (r.get("order-status") or "") == "Cancelled" or not r.get("purchase-date"):
            continue
        yield r, _ist_day(r["purchase-date"]), int(r.get("quantity") or 0)


def units_by_asin_day(rows: list[dict]) -> tuple[dict, dict]:
    units: dict[str, dict[str, int]] = {}
    titles: dict[str, str] = {}
    for r, day, qty in _live(rows):
        a = r.get("asin") or ""
        per = units.setdefault(a, {})
        per[day] = per.get(day, 0) + qty
        titles.setdefault(a, (r.get("product-name") or a)[:60])
    return units, titles


def fba_units_by_sku(rows: list[dict], *, since: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r, day, qty in _live(rows):
        if r.get("fulfillment-channel") == "Amazon" and day >= since:
            out[r.get("sku") or ""] = out.get(r.get("sku") or "", 0) + qty
    return out


def fba_units_by_asin(rows: list[dict], *, since: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r, day, qty in _live(rows):
        if r.get("fulfillment-channel") == "Amazon" and day >= since:
            out[r.get("asin") or ""] = out.get(r.get("asin") or "", 0) + qty
    return out


# ─── top ASINs ───────────────────────────────────────────────────────────────


def _traffic_by_child(doc: dict) -> dict:
    out = {}
    for row in (doc or {}).get("salesAndTrafficByAsin") or []:
        t = row.get("trafficByAsin") or {}
        out[row.get("childAsin")] = (int(t.get("sessions") or 0), float(t.get("unitSessionPercentage") or 0) / 100)
    return out


def merge_yesterday_units(units: dict, traffic_doc: dict, yesterday: str) -> dict:
    """Yesterday's units = the higher of the orders report and the business report.

    The flat-file orders report can lag by hours at brief time, so a selling ASIN read 0 for yesterday
    (22 Nov: Chana Sattu 500 g showed 0 while the business report had 2). The business report's
    ``unitsOrdered`` for the single day is the better figure for "did it sell yesterday".
    """
    for row in (traffic_doc or {}).get("salesAndTrafficByAsin") or []:
        a = row.get("childAsin")
        n = int((row.get("salesByAsin") or {}).get("unitsOrdered") or 0)
        if a and n:
            per = units.setdefault(a, {})
            per[yesterday] = max(per.get(yesterday, 0), n)
    return units


async def asins(*, client, today: date, sleep=asyncio.sleep, rows=None) -> dict:
    rows = rows if rows is not None else await orders_rows(client=client, today=today, sleep=sleep)
    units, titles = units_by_asin_day(rows)
    y = today - timedelta(days=1)
    opts = {"asinGranularity": "CHILD", "dateGranularity": "DAY"}
    ydoc = await fetch_report(TRAFFIC_REPORT, y, y, client=client, options=opts, fmt="json", sleep=sleep)
    merge_yesterday_units(units, ydoc, y.isoformat())
    ty = _traffic_by_child(ydoc)
    t7 = _traffic_by_child(await fetch_report(TRAFFIC_REPORT, y - timedelta(days=7), y - timedelta(days=1),
                                              client=client, options=opts, fmt="json", sleep=sleep))
    traffic = {}
    for a in set(ty) | set(t7):
        sy, cy = ty.get(a, (0, 0.0))
        s7, c7 = t7.get(a, (0, 0.0))
        traffic[a] = {"sessions_y": sy, "sessions_7d_avg": s7 / 7, "cvr_y": cy, "cvr_7d": c7}
    return {"units": units, "titles": titles, "traffic": traffic}


# ─── FBA stock and inbound ───────────────────────────────────────────────────


async def stock(*, client, today: date, sleep=asyncio.sleep, rows=None) -> dict:
    from app.inventory.fetch import fetch_summaries

    rows = rows if rows is not None else await orders_rows(client=client, today=today, sleep=sleep)
    sold = fba_units_by_sku(rows, since=(today - timedelta(days=30)).isoformat())
    skus = []
    for s in await fetch_summaries(sleep=sleep):
        d = s.get("inventoryDetails") or {}
        inbound = sum(int(d.get(k) or 0) for k in
                      ("inboundWorkingQuantity", "inboundShippedQuantity", "inboundReceivingQuantity"))
        skus.append({"sku": s.get("sellerSku"), "asin": s.get("asin"), "title": (s.get("productName") or "")[:60],
                     "fulfillable": int(d.get("fulfillableQuantity") or 0), "inbound": inbound,
                     "units_30d": sold.get(s.get("sellerSku"), 0)})
    return {"skus": skus}


async def inbound(*, client, today: date, sleep=asyncio.sleep) -> dict:
    params = {"MarketplaceId": _market(), "QueryType": "SHIPMENT", "ShipmentStatusList": INBOUND_STATUSES}
    out = []
    for _ in range(10):
        body = await spapi._get("/fba/inbound/v0/shipments", params, client=client)
        pay = body.get("payload") or {}
        out += [{"id": s.get("ShipmentId"), "name": s.get("ShipmentName"), "status": s.get("ShipmentStatus")}
                for s in pay.get("ShipmentData") or []]
        token = pay.get("NextToken")
        if not token:
            break
        params = {"MarketplaceId": _market(), "QueryType": "NEXT_TOKEN", "NextToken": token}
        await sleep(0.6)
    return {"shipments": out}


# ─── Easy Ship ───────────────────────────────────────────────────────────────


async def easy_ship(*, client, today: date, sleep=asyncio.sleep, now: datetime | None = None) -> dict:
    """Unshipped MFN (Easy Ship / self-ship) orders from the last 14 days.

    Queried directly by order status: `fetch_easy_ship_orders` pages oldest-first and stops at 10
    pages, so on this account it never reaches today's unshipped orders (measured 20 Nov: 1,005
    delivered orders read, 0 of the 84 unshipped)."""
    params = {"MarketplaceIds": _market(), "OrderStatuses": "Unshipped,PartiallyShipped",
              "FulfillmentChannels": "MFN", "MaxResultsPerPage": 100,
              "CreatedAfter": ist.utc_instant(today - timedelta(days=14))}
    out = []
    for page in range(10):
        body = await spapi._get("/orders/v0/orders", params, client=client)
        pay = body.get("payload") or {}
        for o in pay.get("Orders") or []:
            ship_by = o.get("LatestShipDate")
            if ship_by:
                ship_by = datetime.fromisoformat(ship_by.replace("Z", "+00:00")).isoformat()
            out.append({"id": o.get("AmazonOrderId"), "latest_ship_date_utc": ship_by,
                        "status": o.get("OrderStatus"), "easyship_status": o.get("EasyShipShipmentStatus")})
        token = pay.get("NextToken")
        if not token:
            break
        params = {"MarketplaceIds": _market(), "NextToken": token}
        await sleep(22.5)   # getOrders: one call per ~22 s once the burst is spent
    return {"orders": out, "now_utc": (now or datetime.now(timezone.utc)).isoformat()}


# ─── returns, feedback, health, listings ─────────────────────────────────────


async def returns(*, client, today: date, sleep=asyncio.sleep, rows=None) -> dict:
    rows = rows if rows is not None else await orders_rows(client=client, today=today, sleep=sleep)
    start = today - timedelta(days=7)
    raw = await fetch_report(RETURNS_REPORT, start, today - timedelta(days=1), client=client, sleep=sleep)
    since = (today - timedelta(days=30)).isoformat()
    out = [{"asin": r.get("asin"), "title": (r.get("product-name") or "")[:60], "qty": int(r.get("quantity") or 0),
            "reason": r.get("reason") or ""} for r in raw]
    return {"rows": out, "units_30d": fba_units_by_asin(rows, since=since)}


def _feedback_date(s: str) -> str | None:
    for fmt in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return datetime.strptime(s.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def feedback_rows(raw: list[dict]) -> list[dict]:
    """Only what the rules need. The rater's email is dropped here and never stored."""
    return [{"order_id": r.get("Order ID"), "date": _feedback_date(r.get("Date") or ""),
             "rating": int(r.get("Rating") or 0), "comment": (r.get("Comments") or "")[:300]} for r in raw]


async def feedback(*, client, today: date, sleep=asyncio.sleep) -> dict:
    raw = await fetch_report(FEEDBACK_REPORT, today - timedelta(days=30), today - timedelta(days=1),
                             client=client, sleep=sleep)
    return {"rows": feedback_rows(raw), "as_of": today.isoformat()}


def _rate(block):
    return float(block["rate"]) if isinstance(block, dict) and block.get("rate") is not None else None


def health_section(doc: dict) -> dict:
    metrics = ((doc or {}).get("performanceMetrics") or [{}])[0] or {}
    odr = metrics.get("orderDefectRate") or {}
    odr_rates = [r for r in (_rate(odr.get("afn")), _rate(odr.get("mfn"))) if r is not None]
    violations = {k: int((v or {}).get("defectsCount") or 0) for k, v in metrics.items()
                  if isinstance(v, dict) and ("Violation" in k or "Complaint" in k)}
    return {"odr": max(odr_rates) if odr_rates else None,
            "late_shipment": _rate(metrics.get("lateShipmentRate")),
            "cancellation": _rate(metrics.get("preFulfillmentCancellationRate")),
            "valid_tracking": _rate(metrics.get("validTrackingRate")),
            "violations": violations}


async def health(*, client, today: date, sleep=asyncio.sleep) -> dict:
    return health_section(await fetch_report(HEALTH_REPORT, None, None, client=client, fmt="json", sleep=sleep))


async def listings(*, client, today: date, sleep=asyncio.sleep) -> dict:
    raw = await fetch_report(SUPPRESSED_REPORT, None, None, client=client, sleep=sleep)
    low = [{k.strip().lower(): v for k, v in r.items() if k} for r in raw]
    return {"suppressed": [{"sku": r.get("sku"), "asin": r.get("asin"),
                            "reason": r.get("issue description") or r.get("reason") or r.get("status") or ""}
                           for r in low]}
