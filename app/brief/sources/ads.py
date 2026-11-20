"""Morning brief: ads spend and sales per campaign per day, 8 days ending yesterday. Read-only.

Uses the same DAILY targeting reports the Ads tab uses (`app.ads.reports.fetch_targeting`), summed to
campaign grain here. SP sales are `sales7d`; SB reports plain `sales`. An SB failure (SB reports are
often throttled) keeps the SP figures and says so in ``partial``.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

import httpx

from app.ads.reports import fetch_targeting
from app.ads.spapi_ads import fetch_campaigns, fetch_sb_campaigns
from app.config import get_settings


def _sum(rows: list[dict], kind: str, out: dict) -> None:
    sales_key = "sales7d" if kind == "SP" else "sales"
    for r in rows:
        cid = str(r.get("campaignId") or "")
        day = str(r.get("date") or "")[:10]
        if not cid or not day:
            continue
        c = out.setdefault(cid, {"id": cid, "name": r.get("campaignName") or cid, "type": kind,
                                 "daily_budget": None, "days": {}})
        d = c["days"].setdefault(day, {"cost": 0.0, "sales": 0.0})
        d["cost"] = round(d["cost"] + float(r.get("cost") or 0), 2)
        d["sales"] = round(d["sales"] + float(r.get(sales_key) or 0), 2)


async def ads(*, today: date, sleep=asyncio.sleep) -> dict:
    start = (today - timedelta(days=8)).isoformat()
    end = (today - timedelta(days=1)).isoformat()
    camps: dict[str, dict] = {}
    partial = []
    _sum(await fetch_targeting(start, end, daily=True, ad_product="sp", sleep=sleep), "SP", camps)
    try:
        _sum(await fetch_targeting(start, end, daily=True, ad_product="sb", sleep=sleep), "SB", camps)
    except Exception as exc:  # noqa: BLE001 - SB is optional; SP figures still stand
        partial.append(f"SB report failed: {type(exc).__name__}")
    budgets: dict[str, float | None] = {}
    try:
        async with httpx.AsyncClient(timeout=get_settings().ads_timeout) as client:
            for lister in (fetch_campaigns, fetch_sb_campaigns):
                for c in await lister(client):
                    budgets[str(c.get("campaign_id"))] = c.get("daily_budget")
    except Exception as exc:  # noqa: BLE001 - budgets only feed the "capped" flag
        partial.append(f"budgets unavailable: {type(exc).__name__}")
    for cid, c in camps.items():
        b = budgets.get(cid)
        c["daily_budget"] = float(b) if b else None
    out = {"campaigns": list(camps.values())}
    if partial:
        out["partial"] = "; ".join(partial)
    return out
