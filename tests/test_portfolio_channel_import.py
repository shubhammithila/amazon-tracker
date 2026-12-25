"""POST /portfolio/channels/import and the stored rows it feeds the Portfolio tab with."""
import pytest

from app.config import get_settings
from app.portfolio import channel_store

ROW = {"day": "2026-12-20", "channel": "flipkart", "asin": "b0fd1bpyt3", "sales": 300, "refunded": 0,
       "fees": 90, "net": 210, "units_ordered": 1, "units_refunded": 0}


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setattr(get_settings(), "channel_import_token", "t0ken-xyz")
    return "t0ken-xyz"


async def test_import_needs_the_token(client, token):
    r = await client.post("/portfolio/channels/import", json={"rows": [ROW]})
    assert r.status_code == 401
    r = await client.post("/portfolio/channels/import", json={"rows": [ROW]}, headers={"X-Channel-Token": "wrong"})
    assert r.status_code == 401


async def test_import_is_off_without_a_configured_token(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "channel_import_token", "")
    r = await client.post("/portfolio/channels/import", json={"rows": [ROW]}, headers={"X-Channel-Token": ""})
    assert r.status_code == 404


async def test_import_stores_and_a_rerun_replaces_the_day(client, token, read_committed):
    h = {"X-Channel-Token": token}
    r = await client.post("/portfolio/channels/import", json={"rows": [ROW, {**ROW, "asin": "B0CY84RYRG"}]}, headers=h)
    assert r.status_code == 200 and r.json()["rows"] == 2
    r = await client.post("/portfolio/channels/import", json={"rows": [{**ROW, "sales": 500, "net": 350}]}, headers=h)
    assert r.status_code == 200
    got = await read_committed(channel_store.load, ("2026-12-01", "2026-12-31"))
    assert list(got["flipkart"]) == ["B0FD1BPYT3"]        # the day was replaced, not appended to
    assert got["flipkart"]["B0FD1BPYT3"]["sales"] == 500.0


async def test_import_refuses_a_bad_row(client, token):
    r = await client.post("/portfolio/channels/import", json={"rows": [{**ROW, "channel": "meesho"}]},
                          headers={"X-Channel-Token": token})
    assert r.status_code == 422 and "channel" in r.json()["detail"]


async def test_load_sums_the_window_only(db, read_committed):
    await channel_store.replace(db, channel_store.validate([
        ROW, {**ROW, "day": "2026-12-21", "sales": 100, "net": 70}, {**ROW, "day": "2026-11-01", "sales": 999}]))
    got = await read_committed(channel_store.load, ("2026-12-20", "2026-12-21"))
    assert got["flipkart"]["B0FD1BPYT3"]["sales"] == 400.0
    assert got["flipkart"]["B0FD1BPYT3"]["net"] == 280.0


async def test_ad_spend_is_stored_and_unknown_stays_unknown(db, read_committed):
    web = {**ROW, "channel": "website", "ad_spend": 40, "net": 170}
    await channel_store.replace(db, channel_store.validate([
        web, {**web, "day": "2026-12-21", "ad_spend": 10}, ROW]))
    got = await read_committed(channel_store.load, ("2026-12-01", "2026-12-31"))
    assert got["website"]["B0FD1BPYT3"]["ad_spend"] == 50.0
    assert got["flipkart"]["B0FD1BPYT3"]["ad_spend"] is None     # never sent -> not known, not 0


def test_validate_refuses_text_ad_spend():
    with pytest.raises(channel_store.ImportError_):
        channel_store.validate([{**ROW, "ad_spend": "lots"}])
