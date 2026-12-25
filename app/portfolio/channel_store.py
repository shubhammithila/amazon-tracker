"""Store and read `channel_sales_daily` (Flipkart and website figures for the Portfolio tab)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Iterable, Mapping

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChannelSalesDaily
from app.portfolio.channels import OTHER

_NUM = ("sales", "refunded", "fees", "net")


class ImportError_(ValueError):
    """A row the import refuses, with the reason the sync job prints."""


def validate(rows: Iterable[Mapping]) -> list[dict]:
    """Clean rows or raise. Every row needs day, channel, asin; money and units must be numbers."""
    out = []
    for i, r in enumerate(rows):
        ch = str(r.get("channel") or "").strip().lower()
        if ch not in OTHER:
            raise ImportError_(f"row {i}: channel must be one of {', '.join(OTHER)}")
        day = str(r.get("day") or "")
        try:
            date.fromisoformat(day)
        except ValueError:
            raise ImportError_(f"row {i}: day must be YYYY-MM-DD") from None
        asin = str(r.get("asin") or "").strip().upper()
        if len(asin) != 10:
            raise ImportError_(f"row {i}: asin must be 10 characters")
        try:
            clean = {k: round(float(r.get(k) or 0), 2) for k in _NUM}
            clean.update(units_ordered=int(r.get("units_ordered") or 0),
                         units_refunded=int(r.get("units_refunded") or 0))
            spend = r.get("ad_spend")
            clean["ad_spend"] = None if spend is None or spend == "" else round(float(spend), 2)
        except (TypeError, ValueError):
            raise ImportError_(f"row {i}: money and units must be numbers") from None
        out.append({"day": day, "channel": ch, "asin": asin, **clean})
    return out


async def replace(db: AsyncSession, rows: list[dict]) -> dict:
    """Replace every (channel, day) the rows carry. Duplicate (day, channel, asin) rows are added up."""
    merged: dict[tuple, dict] = {}
    for r in rows:
        key = (r["day"], r["channel"], r["asin"])
        if key in merged:
            for k in _NUM + ("units_ordered", "units_refunded"):
                merged[key][k] = round(merged[key][k] + r[k], 2) if k in _NUM else merged[key][k] + r[k]
            a, b = merged[key].get("ad_spend"), r.get("ad_spend")
            merged[key]["ad_spend"] = None if a is None and b is None else round((a or 0) + (b or 0), 2)
        else:
            merged[key] = dict(r)
    spans = {(r["channel"], r["day"]) for r in rows}
    for ch, day in spans:
        await db.execute(delete(ChannelSalesDaily).where(
            ChannelSalesDaily.channel == ch, ChannelSalesDaily.day == day))
    now = datetime.utcnow()
    db.add_all([ChannelSalesDaily(**r, synced_at=now) for r in merged.values()])
    await db.commit()
    return {"rows": len(merged), "days": len({d for _, d in spans})}


async def load(db: AsyncSession, window: tuple[str, str] | None) -> dict[str, dict[str, dict]]:
    """``{channel: {asin: {sales, refunded, fees, net, ad_spend, units_ordered, units_refunded}}}`` summed
    over the window (inclusive); `ad_spend` is None when no stored day knew it. Empty without a window."""
    if not window:
        return {}
    c = ChannelSalesDaily
    q = (select(c.channel, c.asin, func.sum(c.sales), func.sum(c.refunded), func.sum(c.fees), func.sum(c.net),
                func.sum(c.units_ordered), func.sum(c.units_refunded), func.sum(c.ad_spend), func.count(c.ad_spend))
         .where(c.day >= window[0], c.day <= window[1]).group_by(c.channel, c.asin))
    out: dict[str, dict[str, dict]] = {}
    for ch, asin, s, rf, fe, ne, uo, ur, ad, n_ad in (await db.execute(q)).all():
        out.setdefault(ch, {})[asin] = {"sales": float(s or 0), "refunded": float(rf or 0),
                                        "fees": float(fe or 0), "net": float(ne or 0),
                                        "ad_spend": round(float(ad or 0), 2) if n_ad else None,
                                        "units_ordered": int(uo or 0), "units_refunded": int(ur or 0)}
    return out


async def coverage(db: AsyncSession) -> dict[str, dict]:
    """Per channel: first and last day stored and when it was last imported (for the screen's note)."""
    c = ChannelSalesDaily
    q = select(c.channel, func.min(c.day), func.max(c.day), func.max(c.synced_at)).group_by(c.channel)
    return {ch: {"first": a, "last": b, "synced_at": s.isoformat() if s else None}
            for ch, a, b, s in (await db.execute(q)).all()}
