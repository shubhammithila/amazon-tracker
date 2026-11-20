"""Morning brief rules: turn one day's snapshot into flags.

Every function here is pure: a section dict (and, for some areas, earlier snapshots) in, a list of
``Flag`` out. No clock and no I/O, so "yesterday" is always read from the data itself, never from
``date.today()``. Thresholds are module constants so tuning them is a one-line change.

Severity is one of ``action`` (do something today), ``off`` (worth a look) and ``fine``. An area
whose data is present and that raised nothing returns a single ``fine`` flag, so the brief can say
"all fine" per area instead of staying silent.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Literal

Severity = Literal["action", "off", "fine"]

# ── sales ──
SALES_DROP = 0.25
SALES_SPIKE = 0.40
# ── top ASINs ──
TOP_N = 20
ASIN_ACTIVE_DAYS = 5
TRAFFIC_DROP = 0.30
# ── ads ──
ADS_WASTE_SPEND = 500
ADS_MIN_ROAS = 1.5
ADS_SPEND_JUMP = 0.50
#: A campaign averaging less than this a day is too small for a "spend jumped" flag to matter.
ADS_JUMP_MIN_AVG = 200
ADS_CAPPED_SHARE = 0.95
ADS_CAPPED_ROAS = 4.0


@dataclass(frozen=True)
class Flag:
    area: str
    severity: Severity
    title: str
    figure: str
    compare: str
    reason: str
    action: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def format_inr(amount: float) -> str:
    """Whole rupees with Indian digit grouping: 395297 -> "₹3,95,297"."""
    n = int(round(abs(amount)))
    s = str(n)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return ("-" if amount < 0 and n else "") + "₹" + s


def _pct(change: float) -> str:
    return f"{abs(change) * 100:.0f}%"


def _day(s: str) -> date:
    return date.fromisoformat(s)


# ─── sales ───────────────────────────────────────────────────────────────────


def sales_flags(section: dict) -> list[Flag]:
    days = section.get("days") or []
    if not days:
        return []
    by_date = {d["date"]: float(d.get("revenue") or 0) for d in days}
    y = max(by_date)
    yd = _day(y)
    rev = by_date[y]
    base_days = [(yd - timedelta(days=7 * k)).isoformat() for k in range(1, 5)]
    base_vals = [by_date[d] for d in base_days if d in by_date]
    weekday = yd.strftime("%A")
    base = sum(base_vals) / len(base_vals) if base_vals else 0.0
    figure = f"{format_inr(rev)} yesterday"
    if base <= 0:
        return [Flag("sales", "fine", "Sales", figure, "no same-weekday history yet", "no baseline to compare")]
    change = (rev - base) / base
    compare = f"usual {weekday} {format_inr(base)} (last {len(base_vals)} weeks)"
    if change <= -SALES_DROP:
        return [Flag("sales", "off", f"Sales down {_pct(change)} on a usual {weekday}", figure, compare,
                     f"{_pct(change)} below the same-weekday average",
                     "Check stock-outs, suppressed listings and ad spend for the top ASINs")]
    if change >= SALES_SPIKE:
        return [Flag("sales", "off", f"Sales up {_pct(change)} on a usual {weekday}", figure, compare,
                     f"{_pct(change)} above the same-weekday average",
                     "Check stock cover on the ASINs driving it")]
    return [Flag("sales", "fine", "Sales", figure, compare, f"within {_pct(SALES_DROP)} of usual")]


# ─── top ASINs ───────────────────────────────────────────────────────────────


def asin_flags(section: dict) -> list[Flag]:
    units = section.get("units") or {}
    titles = section.get("titles") or {}
    traffic = section.get("traffic") or {}
    if not units and not traffic:
        return []
    all_days = {d for per in units.values() for d in per}
    if not all_days:
        return []
    y = _day(max(all_days))
    prior = [(y - timedelta(days=n)).isoformat() for n in range(1, 8)]
    ranked = sorted(units, key=lambda a: sum(units[a].values()), reverse=True)[:TOP_N]
    out: list[Flag] = []
    for asin in ranked:
        per = units[asin]
        active = sum(1 for d in prior if per.get(d, 0) > 0)
        if active >= ASIN_ACTIVE_DAYS and per.get(y.isoformat(), 0) == 0:
            name = titles.get(asin) or asin
            out.append(Flag("asins", "action", f"{name} ({asin}) sold nothing yesterday",
                            "0 units yesterday", f"sold on {active} of the previous 7 days",
                            "a regular top seller stopped",
                            "Check the listing is active, in stock and has the buy box"))
    for asin in ranked:
        t = traffic.get(asin)
        if not t:
            continue
        name = titles.get(asin) or asin
        avg = float(t.get("sessions_7d_avg") or 0)
        if avg > 0:
            change = (float(t.get("sessions_y") or 0) - avg) / avg
            if change <= -TRAFFIC_DROP:
                out.append(Flag("asins", "off", f"{name} ({asin}) sessions down {_pct(change)}",
                                f"{t.get('sessions_y')} sessions yesterday", f"7-day average {avg:.0f}",
                                f"traffic {_pct(change)} below its 7-day average",
                                "Check its ads, search rank and price"))
        cvr7 = float(t.get("cvr_7d") or 0)
        if cvr7 > 0:
            change = (float(t.get("cvr_y") or 0) - cvr7) / cvr7
            if change <= -TRAFFIC_DROP:
                out.append(Flag("asins", "off", f"{name} ({asin}) conversion down {_pct(change)}",
                                f"{float(t.get('cvr_y') or 0) * 100:.1f}% yesterday",
                                f"7-day {cvr7 * 100:.1f}%", f"conversion {_pct(change)} below its 7-day level",
                                "Check price, reviews and buy box"))
    return out or [Flag("asins", "fine", "Top ASINs", f"{len(ranked)} checked", "previous 7 days", "no stalls or drops")]


# ─── ads ─────────────────────────────────────────────────────────────────────


def ads_flags(section: dict) -> list[Flag]:
    camps = section.get("campaigns") or []
    all_days = {d for c in camps for d in (c.get("days") or {})}
    if not all_days:
        return []
    y = _day(max(all_days))
    ys = y.isoformat()
    week = [(y - timedelta(days=n)).isoformat() for n in range(0, 7)]
    before = [(y - timedelta(days=n)).isoformat() for n in range(1, 8)]
    out: list[Flag] = []
    tot_cost = tot_sales = 0.0
    for c in camps:
        days = c.get("days") or {}
        name = c.get("name") or c.get("id")
        yc = float((days.get(ys) or {}).get("cost") or 0)
        ysales = float((days.get(ys) or {}).get("sales") or 0)
        tot_cost += yc
        tot_sales += ysales
        cost7 = sum(float((days.get(d) or {}).get("cost") or 0) for d in week)
        sales7 = sum(float((days.get(d) or {}).get("sales") or 0) for d in week)
        if cost7 > ADS_WASTE_SPEND and sales7 == 0:
            out.append(Flag("ads", "action", f"{name}: spending with no sales",
                            f"{format_inr(cost7)} spent in 7 days, ₹0 sales", "7 days to yesterday",
                            f"over {format_inr(ADS_WASTE_SPEND)} spent without a single sale",
                            "Pause it or review its targets and bids"))
        prev = [float((days.get(d) or {}).get("cost") or 0) for d in before if d in days]
        avg = sum(prev) / len(prev) if prev else 0.0
        if avg >= ADS_JUMP_MIN_AVG and (yc - avg) / avg >= ADS_SPEND_JUMP:
            out.append(Flag("ads", "off", f"{name}: spend jumped", f"{format_inr(yc)} yesterday",
                            f"7-day average {format_inr(avg)}", f"spend up {_pct((yc - avg) / avg)}",
                            "Check what changed: bids, new targets or placements"))
        budget = c.get("daily_budget")
        if budget and yc >= ADS_CAPPED_SHARE * float(budget) and yc > 0 and ysales / yc > ADS_CAPPED_ROAS:
            out.append(Flag("ads", "off", f"{name}: out of budget while profitable",
                            f"{format_inr(yc)} of {format_inr(float(budget))} budget, ROAS {ysales / yc:.2f}",
                            "yesterday", "budget capped with ROAS above "
                            f"{ADS_CAPPED_ROAS:g}", "Consider raising its daily budget"))
    if tot_cost > 0 and tot_sales / tot_cost < ADS_MIN_ROAS:
        out.insert(0, Flag("ads", "action", "Ads ROAS below target yesterday",
                           f"ROAS {tot_sales / tot_cost:.2f} ({format_inr(tot_cost)} spent, {format_inr(tot_sales)} sales)",
                           f"target {ADS_MIN_ROAS:g}", "ad spend is close to or above the sales it brings",
                           "Review the biggest spenders and cut bids on non-converting targets"))
    if out:
        return out
    roas = f"ROAS {tot_sales / tot_cost:.2f}" if tot_cost else "no spend"
    return [Flag("ads", "fine", "Ads", f"{format_inr(tot_cost)} spent yesterday, {roas}", "7 days", "no waste or jumps")]
