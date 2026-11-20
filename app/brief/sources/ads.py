"""Morning brief: ads spend and sales per campaign per day, 8 days ending yesterday. Read-only.

Uses the campaign-grain DAILY reports (`report="campaign"` in `app.ads.reports.fetch_targeting`), which
also carry each campaign's budget. (Targeting reports were tried first and took over 15 minutes.) SP sales are `sales7d`; SB reports plain `sales`. An SB failure (SB reports are
often throttled) keeps the SP figures and says so in ``partial``.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

from app.ads.reports import fetch_targeting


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
        if r.get("campaignBudgetAmount"):
            c["daily_budget"] = float(r["campaignBudgetAmount"])


async def ads(*, today: date, sleep=asyncio.sleep) -> dict:
    start = (today - timedelta(days=8)).isoformat()
    end = (today - timedelta(days=1)).isoformat()
    camps: dict[str, dict] = {}
    partial = []
    # Concurrent: each report waits ~15 minutes in Amazon's queue however small it is (measured
    # 20 Nov: 93 SP rows took 17 min, 40 SB rows 15 min), so one after the other cost 32 minutes.
    async def sb():
        try:
            return await fetch_targeting(start, end, daily=True, ad_product="sb", sleep=sleep, report="campaign")
        except Exception as exc:  # noqa: BLE001 - SB is optional; SP figures still stand
            partial.append(f"SB report failed: {type(exc).__name__}")
            return []

    sp_rows, sb_rows = await asyncio.gather(
        fetch_targeting(start, end, daily=True, ad_product="sp", sleep=sleep, report="campaign"), sb())
    _sum(sp_rows, "SP", camps)
    _sum(sb_rows, "SB", camps)
    out = {"campaigns": list(camps.values())}
    if partial:
        out["partial"] = "; ".join(partial)
    return out
