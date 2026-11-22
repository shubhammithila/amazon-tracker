"""Morning brief: the generic SP-API report helper and the Amazon section builders. No live calls:
SP-API's `_get`/`_post` are replaced and the report download goes through `httpx.MockTransport`."""
import gzip
import json
from datetime import date

import httpx
import pytest

from app.brief import sp_reports
from app.brief.sources import amazon
from app.shipment import spapi

TODAY = date(2026, 11, 20)


def _client(body: bytes) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=body)))


def _fake_report(monkeypatch, states, *, gzip_doc=True):
    calls = {"post": [], "get": []}

    async def post(path, body=None, client=None, method="POST"):
        calls["post"].append((path, body))
        return {"reportId": "R1"}

    seq = iter(states)

    async def get(path, params=None, client=None):
        calls["get"].append(path)
        if path.endswith("/reports/R1"):
            state = next(seq)
            return {"processingStatus": state, "reportDocumentId": "D1"}
        return {"url": "https://example.invalid/doc", **({"compressionAlgorithm": "GZIP"} if gzip_doc else {})}

    monkeypatch.setattr(spapi, "_post", post)
    monkeypatch.setattr(spapi, "_get", get)
    return calls


async def _nosleep(_):
    return None


@pytest.mark.anyio
async def test_fetch_report_tsv(monkeypatch):
    calls = _fake_report(monkeypatch, ["IN_QUEUE", "DONE"])
    async with _client(gzip.compress(b"asin\tqty\nB01\t2\n")) as c:
        rows = await sp_reports.fetch_report("GET_X", date(2026, 11, 13), date(2026, 11, 19), client=c, sleep=_nosleep)
    assert rows == [{"asin": "B01", "qty": "2"}]
    body = calls["post"][0][1]
    assert body["reportType"] == "GET_X"
    assert body["dataStartTime"] == "2026-11-12T18:30Z"   # 13 Nov 00:00 IST
    assert body["dataEndTime"] == "2026-11-19T18:30Z"     # end of 19 Nov IST


@pytest.mark.anyio
async def test_fetch_report_json_without_dates(monkeypatch):
    calls = _fake_report(monkeypatch, ["DONE"], gzip_doc=False)
    async with _client(b'{"performanceMetrics": []}') as c:
        out = await sp_reports.fetch_report("GET_V2_SELLER_PERFORMANCE_REPORT", None, None, client=c,
                                            fmt="json", sleep=_nosleep)
    assert out == {"performanceMetrics": []}
    assert "dataStartTime" not in calls["post"][0][1]


@pytest.mark.anyio
async def test_fetch_report_fatal_raises(monkeypatch):
    _fake_report(monkeypatch, ["FATAL"])
    async with _client(b"") as c:
        with pytest.raises(sp_reports.ReportFailed):
            await sp_reports.fetch_report("GET_X", TODAY, TODAY, client=c, sleep=_nosleep)


@pytest.mark.anyio
async def test_sales_section_shape(monkeypatch):
    seen = {}

    async def get(path, params=None, client=None):
        seen["params"] = params
        payload = [{"interval": f"2026-10-{22 + i:02d}T00:00+05:30--x" if i < 10 else f"2026-11-{i - 9:02d}T00:00+05:30--x",
                    "unitCount": 10, "orderCount": 9, "totalSales": {"amount": "1234.5", "currencyCode": "INR"}}
                   for i in range(29)]
        return {"payload": payload}

    monkeypatch.setattr(spapi, "_get", get)
    sec = await amazon.sales(client=None, today=TODAY, sleep=_nosleep)
    assert len(sec["days"]) == 29
    assert sec["days"][0]["date"] == "2026-10-22"
    assert sec["days"] == sorted(sec["days"], key=lambda d: d["date"])
    assert isinstance(sec["days"][0]["revenue"], float) and sec["days"][0]["revenue"] == 1234.5
    assert seen["params"]["interval"] == "2026-10-22T00:00:00+05:30--2026-11-20T00:00:00+05:30"
    assert seen["params"]["granularity"] == "Day"


def test_asins_units_by_day_excludes_cancelled():
    rows = [
        {"amazon-order-id": "1", "purchase-date": "2026-11-19T04:00:00+00:00", "order-status": "Shipped",
         "fulfillment-channel": "Amazon", "sku": "S1", "asin": "B01", "quantity": "1", "product-name": "Chana Sattu"},
        {"amazon-order-id": "2", "purchase-date": "2026-11-19T10:00:00+00:00", "order-status": "Shipped",
         "fulfillment-channel": "Merchant", "sku": "S1-ES", "asin": "B01", "quantity": "2", "product-name": "Chana Sattu"},
        {"amazon-order-id": "3", "purchase-date": "2026-11-19T11:00:00+00:00", "order-status": "Cancelled",
         "fulfillment-channel": "Amazon", "sku": "S1", "asin": "B01", "quantity": "5", "product-name": "Chana Sattu"},
        # 19 Nov 20:00 UTC is 20 Nov 01:30 IST: belongs to the 20th
        {"amazon-order-id": "4", "purchase-date": "2026-11-19T20:00:00+00:00", "order-status": "Pending",
         "fulfillment-channel": "Amazon", "sku": "S1", "asin": "B01", "quantity": "1", "product-name": "Chana Sattu"},
    ]
    units, titles = amazon.units_by_asin_day(rows)
    assert units["B01"]["2026-11-19"] == 3
    assert units["B01"]["2026-11-20"] == 1
    assert titles["B01"] == "Chana Sattu"
    assert amazon.fba_units_by_sku(rows, since="2026-11-01") == {"S1": 2}


def test_health_tolerates_missing_fields():
    doc = {"performanceMetrics": [{"orderDefectRate": {"afn": {"rate": 0.002}, "mfn": {"rate": 0.006}}}]}
    sec = amazon.health_section(doc)
    assert sec["odr"] == 0.006
    assert sec["late_shipment"] is None
    assert sec["violations"] == {}


def test_health_reads_rates_and_violations():
    doc = {"performanceMetrics": [{
        "lateShipmentRate": {"rate": 0.01}, "preFulfillmentCancellationRate": {"rate": 0.005},
        "validTrackingRate": {"rate": 0.99}, "listingPolicyViolations": {"defectsCount": 2},
        "productAuthenticityCustomerComplaints": {"defectsCount": 0},
    }]}
    sec = amazon.health_section(doc)
    assert (sec["late_shipment"], sec["cancellation"], sec["valid_tracking"]) == (0.01, 0.005, 0.99)
    assert sec["violations"] == {"listingPolicyViolations": 2, "productAuthenticityCustomerComplaints": 0}


def test_feedback_rows_drop_email_and_parse_dates():
    raw = [{"Date": "19/11/26", "Rating": "1", "Comments": "late", "Response": "", "Order ID": "402-1",
            "Rater Email": "x@example.com"}]
    rows = amazon.feedback_rows(raw)
    assert rows == [{"order_id": "402-1", "date": "2026-11-19", "rating": 1, "comment": "late"}]
    assert "x@example.com" not in json.dumps(rows)


@pytest.mark.anyio
async def test_easy_ship_reads_unshipped_mfn_orders(monkeypatch):
    seen = []

    async def get(path, params=None, client=None):
        seen.append((path, dict(params or {})))
        return {"payload": {"Orders": [
            {"AmazonOrderId": "171-1", "OrderStatus": "Unshipped", "LatestShipDate": "2026-11-19T18:29:59Z",
             "EasyShipShipmentStatus": "PendingSchedule"},
            {"AmazonOrderId": "171-2", "OrderStatus": "Unshipped", "LatestShipDate": "2026-11-21T18:29:59Z",
             "EasyShipShipmentStatus": "PendingPickUp"},
        ]}}

    monkeypatch.setattr(spapi, "_get", get)
    from datetime import datetime, timezone
    sec = await amazon.easy_ship(client=None, today=TODAY, sleep=_nosleep,
                                 now=datetime(2026, 11, 20, 4, 0, tzinfo=timezone.utc))
    path, params = seen[0]
    assert path == "/orders/v0/orders"
    assert params["OrderStatuses"] == "Unshipped,PartiallyShipped" and params["FulfillmentChannels"] == "MFN"
    assert [o["id"] for o in sec["orders"]] == ["171-1", "171-2"]
    assert sec["orders"][0]["latest_ship_date_utc"] == "2026-11-19T18:29:59+00:00"
    assert sec["now_utc"] == "2026-11-20T04:00:00+00:00"


def test_returns_units_are_fba_30_days():
    rows = [{"amazon-order-id": "1", "purchase-date": "2026-10-25T04:00:00+00:00", "order-status": "Shipped",
             "fulfillment-channel": "Amazon", "sku": "S1", "asin": "B01", "quantity": "2", "product-name": "x"},
            {"amazon-order-id": "2", "purchase-date": "2026-11-18T04:00:00+00:00", "order-status": "Shipped",
             "fulfillment-channel": "Merchant", "sku": "S1", "asin": "B01", "quantity": "5", "product-name": "x"}]
    assert amazon.fba_units_by_asin(rows, since="2026-10-21") == {"B01": 2}


def test_yesterday_units_use_business_report_when_orders_report_lags():
    # The flat-file orders report can miss yesterday's late orders at brief time (seen 22 Nov:
    # 0 units for Chana Sattu 500 g while the business report showed 2).
    units = {"B01": {"2026-11-20": 3}, "B02": {"2026-11-21": 5}}
    doc = {"salesAndTrafficByAsin": [
        {"childAsin": "B01", "salesByAsin": {"unitsOrdered": 2}, "trafficByAsin": {}},
        {"childAsin": "B02", "salesByAsin": {"unitsOrdered": 4}, "trafficByAsin": {}},
        {"childAsin": "B03", "salesByAsin": {"unitsOrdered": 1}, "trafficByAsin": {}},
    ]}
    out = amazon.merge_yesterday_units(units, doc, "2026-11-21")
    assert out["B01"]["2026-11-21"] == 2      # filled from the business report
    assert out["B02"]["2026-11-21"] == 5      # orders report already higher: kept
    assert out["B03"]["2026-11-21"] == 1      # ASIN only in the business report
