"""Morning brief: Shiprocket and Shopify sources against `httpx.MockTransport` (no live calls)."""
import json
from datetime import date, datetime, timezone

import httpx
import pytest

from app import config
from app.brief.sources import shiprocket as sr
from app.brief.sources import shopify as sh

NOW = datetime(2026, 11, 20, 4, 0, tzinfo=timezone.utc)   # 09:30 IST
TODAY = date(2026, 11, 20)


@pytest.fixture
def creds(monkeypatch):
    monkeypatch.setenv("SHIPROCKET_EMAIL", "ops@example.com")
    monkeypatch.setenv("SHIPROCKET_PASSWORD", "s3cret-pw")
    monkeypatch.setenv("SHOPIFY_SHOP", "mithila.myshopify.com")
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "cid")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "csecret")
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


@pytest.fixture
def no_creds(monkeypatch):
    for k in ("SHIPROCKET_EMAIL", "SHIPROCKET_PASSWORD", "SHOPIFY_SHOP", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET"):
        monkeypatch.setenv(k, "")
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


def _sr_order(oid, status, created, awb=""):
    return {"id": int(oid), "channel_order_id": oid, "status": status, "created_at": created,
            "updated_at": created, "shipments": [{"awb": awb}]}


def _sr_handler(orders, ndr=()):
    def handle(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/login"):
            return httpx.Response(200, json={"token": "tok"})
        if req.url.path.endswith("/orders"):
            return httpx.Response(200, json={"data": orders, "meta": {"pagination": {"total_pages": 1}}})
        if "/ndr/" in req.url.path:
            return httpx.Response(200, json={"data": list(ndr)})
        return httpx.Response(404)
    return handle


@pytest.mark.anyio
async def test_shiprocket_unassigned_and_pickup(creds):
    orders = [
        _sr_order("5066", "NEW", "19 Nov 2026, 03:30 AM"),                    # 30 h old, no AWB
        _sr_order("5101", "NEW", "20 Nov 2026, 07:30 AM"),                    # 2 h old
        _sr_order("5002", "READY TO SHIP", "17 Nov 2026, 09:30 PM", awb="19041979873273"),  # 60 h old
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(_sr_handler(orders, ndr=[{"id": 1}]))) as c:
        sec = await sr.shiprocket(client=c, now_utc=NOW)
    assert sec["unassigned_24h"] == ["5066"]
    assert sec["pickup_pending_48h"] == ["5002"]
    assert sec["ndr_open"] == 1


@pytest.mark.anyio
async def test_no_secrets_in_sections(creds):
    async with httpx.AsyncClient(transport=httpx.MockTransport(_sr_handler([]))) as c:
        sec = await sr.shiprocket(client=c, now_utc=NOW)
    assert "s3cret-pw" not in json.dumps(sec) and "tok" not in json.dumps(sec)


def _shop_handler(orders):
    def handle(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/admin/oauth/access_token"):
            return httpx.Response(200, json={"access_token": "shpat"})
        if req.url.path.endswith("/graphql.json"):
            assert req.headers["X-Shopify-Access-Token"] == "shpat"
            edges = [{"node": o} for o in orders]
            return httpx.Response(200, json={"data": {"orders": {"edges": edges,
                                                                  "pageInfo": {"hasNextPage": False, "endCursor": None}}}})
        return httpx.Response(404)
    return handle


def _shop_order(created, amount, items, cancelled=None):
    return {"createdAt": created, "cancelledAt": cancelled, "totalPriceSet": {"shopMoney": {"amount": str(amount)}},
            "lineItems": {"edges": [{"node": {"quantity": q, "product": p}} for q, p in items]}}


@pytest.mark.anyio
async def test_shopify_daily_revenue_and_oos(creds):
    abc = {"id": "gid://P1", "title": "ABC Sattu 500 g", "totalInventory": 0, "tracksInventory": True}
    chana = {"id": "gid://P2", "title": "Chana Sattu 1 kg", "totalInventory": 10, "tracksInventory": True}
    orders = [
        _shop_order("2026-11-19T06:00:00Z", 499, [(5, abc)]),
        _shop_order("2026-11-19T12:00:00Z", 799, [(1, chana)]),
        _shop_order("2026-11-19T13:00:00Z", 999, [(1, chana)], cancelled="2026-11-19T14:00:00Z"),
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(_shop_handler(orders))) as c:
        sec = await sh.shopify(client=c, today=TODAY)
    by_day = {d["date"]: d["revenue"] for d in sec["days"]}
    assert len(sec["days"]) == 8
    assert by_day["2026-11-19"] == 1298.0
    assert sec["oos_with_sales"] == [{"title": "ABC Sattu 500 g", "units_30d": 5}]


@pytest.mark.anyio
async def test_partners_not_configured_raise(no_creds):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as c:
        with pytest.raises(RuntimeError, match="not configured"):
            await sr.shiprocket(client=c, now_utc=NOW)
        with pytest.raises(RuntimeError, match="not configured"):
            await sh.shopify(client=c, today=TODAY)


@pytest.mark.anyio
async def test_shiprocket_pickup_age_counts_from_awb_assignment(creds):
    old_order_new_awb = _sr_order("5127", "PICKUP SCHEDULED", "18 Nov 2026, 06:56 AM", awb="19041981071813")
    old_order_new_awb["shipments"][0]["awb_assign_date"] = "2026-11-20 07:30:00"   # booked 2 h before NOW
    stale = _sr_order("5003", "PICKUP SCHEDULED", "15 Nov 2026, 10:00 AM", awb="1904")
    stale["shipments"][0]["awb_assign_date"] = "2026-11-17 10:00:00"              # booked 3 days before NOW
    async with httpx.AsyncClient(transport=httpx.MockTransport(_sr_handler([old_order_new_awb, stale]))) as c:
        sec = await sr.shiprocket(client=c, now_utc=NOW)
    assert sec["pickup_pending_48h"] == ["5003"]
