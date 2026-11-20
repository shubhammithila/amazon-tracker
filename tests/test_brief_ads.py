"""Morning brief ads source: report rows summed per campaign per day, budgets attached."""
from datetime import date

import pytest

from app.brief.sources import ads as ads_source

TODAY = date(2026, 11, 20)
D = "2026-11-19"


@pytest.fixture
def fake_ads(monkeypatch):
    calls = []

    async def fetch_targeting(start, end, *, daily=False, ad_product="sp", sleep=None, **kw):
        calls.append((start, end, daily, ad_product))
        if ad_product == "sp":
            return [
                {"campaignId": 1, "campaignName": "Sattu Auto", "date": D, "cost": 100.0, "sales7d": 300.0},
                {"campaignId": 1, "campaignName": "Sattu Auto", "date": D, "cost": 50.0, "sales7d": 0.0},
                {"campaignId": 2, "campaignName": "Rice Exact", "date": D, "cost": 20.0, "sales7d": 0.0},
            ]
        return [{"campaignId": 9, "campaignName": "Brand SB", "date": D, "cost": 70.0, "sales": 210.0}]

    async def campaigns(client):
        return [{"campaign_id": "1", "daily_budget": 1000.0}, {"campaign_id": "2", "daily_budget": None}]

    async def sb_campaigns(client):
        return [{"campaign_id": "9", "daily_budget": 500.0}]

    monkeypatch.setattr(ads_source, "fetch_targeting", fetch_targeting)
    monkeypatch.setattr(ads_source, "fetch_campaigns", campaigns)
    monkeypatch.setattr(ads_source, "fetch_sb_campaigns", sb_campaigns)
    return calls


@pytest.mark.anyio
async def test_ads_sums_by_campaign_and_day(fake_ads):
    sec = await ads_source.ads(today=TODAY)
    by_id = {c["id"]: c for c in sec["campaigns"]}
    assert by_id["1"]["days"][D] == {"cost": 150.0, "sales": 300.0}
    assert by_id["1"]["type"] == "SP" and by_id["1"]["name"] == "Sattu Auto"
    assert by_id["1"]["daily_budget"] == 1000.0
    assert by_id["9"]["type"] == "SB" and by_id["9"]["days"][D] == {"cost": 70.0, "sales": 210.0}
    assert ("2026-11-12", "2026-11-19", True, "sp") in fake_ads


@pytest.mark.anyio
async def test_ads_sb_failure_keeps_sp(fake_ads, monkeypatch):
    async def boom(*a, **k):
        if k.get("ad_product") == "sb":
            raise RuntimeError("429")
        return []

    monkeypatch.setattr(ads_source, "fetch_targeting", boom)
    sec = await ads_source.ads(today=TODAY)
    assert sec["campaigns"] == []
    assert "SB" in sec["partial"]
