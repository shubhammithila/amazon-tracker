"""Morning brief rules: turn one day's snapshot into flags.

Every function here is pure: a section dict (and, for some areas, earlier snapshots) in, a list of
``Flag`` out. No clock and no I/O, so "yesterday" is always read from the data itself, never from
``date.today()``. Thresholds are module constants so tuning them is a one-line change.

Severity is one of ``action`` (do something today), ``off`` (worth a look) and ``fine``. An area
whose data is present and that raised nothing returns a single ``fine`` flag, so the brief can say
"all fine" per area instead of staying silent.
"""
from __future__ import annotations

import re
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


# ═══ operations ══════════════════════════════════════════════════════════════
# Each takes (section, history): history is earlier snapshots, newest first, each
# {"date": "YYYY-MM-DD", "sections": {...}}.

COVER_ACTION_DAYS = 14
COVER_WATCH_DAYS = 21
COVER_EXCESS_DAYS = 120
INBOUND_STUCK_DAYS = 10
BACKLOG_JUMP = 1.5
#: Both must hold for an action: at least RETURNS_QTY returns in 7 days AND above RETURNS_RATE of an
#: average week's FBA sales (measured over 30 days, since returns lag the orders they come from).
RETURNS_QTY = 3
RETURNS_RATE = 0.08
#: Out-of-stock and low-cover flags need at least this many FBA units sold in 30 days.
OOS_MIN_UNITS = 5
#: Excess stock is only worth a flag when it is a real amount of stock.
EXCESS_MIN_UNITS = 100
#: Grouped flags list this many products, biggest first, then "and N more".
LIST_MAX = 6
RETURNS_BAD_REASONS = ("DEFECTIVE", "NOT_AS_DESCRIBED", "DAMAGED_BY_FC", "QUALITY_UNACCEPTABLE")
ODR_MAX = 0.008
LATE_MAX = 0.03
CANCEL_MAX = 0.02
VTR_MIN = 0.97
SHOPIFY_DROP = 0.30
FEEDBACK_FIRST_RUN_DAYS = 2
SHIPROCKET_RTO_JUMP = 1.5
SHIPROCKET_RTO_MIN = 2


def _past(history: list[dict], area: str) -> list[dict]:
    """The given area's section from each earlier snapshot that has it without an error."""
    out = []
    for snap in history:
        sec = (snap.get("sections") or {}).get(area)
        if sec and "error" not in sec:
            out.append(sec)
    return out


def short_name(title: str | None, fallback: str = "") -> str:
    """"MITHILA FOODS 1 Kg Bihari Jeera Chana Sattu (Roasted..." -> "1 Kg Bihari Jeera Chana Sattu"."""
    t = (title or fallback or "").strip()
    t = re.sub(r"^(MITHILA|HOWRAH)\s+FOODS\s+", "", t, flags=re.I)
    t = re.split(r"\s[|(]\s?", t, maxsplit=1)[0].strip()
    return (t[:45].rstrip() + "…") if len(t) > 46 else t


def _listing(items: list[tuple[float, str]]) -> str:
    items = sorted(items, key=lambda x: -x[0])
    text = "; ".join(label for _, label in items[:LIST_MAX])
    return text + (f"; and {len(items) - LIST_MAX} more" if len(items) > LIST_MAX else "")


def _is_flex(sku: str | None) -> bool:
    return "flex" in (sku or "").lower()


def stock_flags(section: dict, history: list[dict]) -> list[Flag]:
    """FBA stock per ASIN. Prime Flex SKUs are excluded from FBA stock (their quantity is a seller-set
    placeholder, ~999) but count as a backup: an ASIN out of FBA stock that still sells via Flex is
    "off", not "action". Several FBA SKUs of one ASIN are pooled."""
    skus = section.get("skus") or []
    by_asin: dict[str, dict] = {}
    for s in skus:
        a = by_asin.setdefault(s.get("asin") or s.get("sku"), {"fba": [], "flex": []})
        a["flex" if _is_flex(s.get("sku")) else "fba"].append(s)
    oos, oos_flex, low, watch, excess = [], [], [], [], []
    for asin, g in by_asin.items():
        if not g["fba"]:
            continue
        ful = sum(int(x.get("fulfillable") or 0) for x in g["fba"])
        inb = sum(int(x.get("inbound") or 0) for x in g["fba"])
        sold = sum(int(x.get("units_30d") or 0) for x in g["fba"])
        top = max(g["fba"], key=lambda x: int(x.get("units_30d") or 0))
        name = short_name(top.get("title"), asin)
        if ful + inb <= 0:
            if sold >= OOS_MIN_UNITS:
                backup = any(int(x.get("fulfillable") or 0) > 0 for x in g["flex"])
                (oos_flex if backup else oos).append((sold, f"{name} ({sold} sold/30d)"))
            continue
        cover = int((ful + inb) / (sold / 30)) if sold else None
        if cover is not None and sold >= OOS_MIN_UNITS and cover < COVER_ACTION_DAYS:
            low.append((sold, f"{name} {cover} days ({ful} + {inb} inbound)"))
        elif cover is not None and sold >= OOS_MIN_UNITS and cover < COVER_WATCH_DAYS:
            watch.append((sold, f"{name} {cover} days"))
        elif ful >= EXCESS_MIN_UNITS and (cover is None or cover > COVER_EXCESS_DAYS):
            excess.append((ful, f"{name} {ful} units ({'no sales' if cover is None else f'{cover} days'})"))
    out: list[Flag] = []

    def n(items, word="product"):
        return f"{len(items)} FBA {word}{'' if len(items) == 1 else 's'}"

    if oos:
        out.append(Flag("stock", "action", f"{n(oos)} out of stock", _listing(oos), "no stock and nothing inbound",
                        "selling products with no FBA stock", "Create FBA shipments for these"))
    if low:
        out.append(Flag("stock", "action", f"{n(low)} run out within {COVER_ACTION_DAYS} days", _listing(low),
                        "days of cover = (stock + inbound) / 30-day sales", f"under {COVER_ACTION_DAYS} days",
                        "Create FBA shipments for these"))
    if oos_flex:
        out.append(Flag("stock", "off", f"{n(oos_flex)} out of FBA stock, selling via Flex", _listing(oos_flex),
                        "Flex offer still has stock", "FBA offer is out; Prime badge may depend on Flex",
                        "Send FBA stock when convenient"))
    if watch:
        out.append(Flag("stock", "off", f"{n(watch)} getting low", _listing(watch), "",
                        f"{COVER_ACTION_DAYS}–{COVER_WATCH_DAYS} days of cover", "Plan the next shipment this week"))
    if excess:
        out.append(Flag("stock", "off", f"{n(excess)} with excess stock", _listing(excess), "",
                        f"over {COVER_EXCESS_DAYS} days of cover", "Hold shipments; consider a deal"))
    if out or not skus:
        return out
    return [Flag("stock", "fine", "FBA stock", f"{sum(1 for g in by_asin.values() if g['fba'])} products", "",
                 f"all selling products have {COVER_WATCH_DAYS}+ days of cover")]


def inbound_flags(section: dict, history: list[dict]) -> list[Flag]:
    ships = section.get("shipments") or []
    past = _past(history, "inbound")
    out: list[Flag] = []
    for s in ships:
        sid, status = s.get("id"), (s.get("status") or "").upper()
        name = f"{s.get('name') or sid} ({sid})"
        if status == "ERROR":
            out.append(Flag("inbound", "action", f"Inbound {name} is in error", "status ERROR", "",
                            "Amazon flagged a problem with this shipment", "Open it in Send to Amazon and fix it"))
        elif status == "SHIPPED":
            # Days stuck = consecutive earlier snapshots that also had it SHIPPED. A day the brief
            # did not run breaks the run, so this can undercount; it never overcounts.
            age = 0
            for sec in past:
                if any(x.get("id") == sid and (x.get("status") or "").upper() == "SHIPPED"
                       for x in sec.get("shipments") or []):
                    age += 1
                else:
                    break
            if age > INBOUND_STUCK_DAYS:
                out.append(Flag("inbound", "action", f"Inbound {name} shipped {age} days ago, not yet receiving",
                                f"SHIPPED for {age} days", f"usual: receiving within {INBOUND_STUCK_DAYS} days",
                                "possibly stuck in transit or at the FC", "Check the carrier tracking or open a case"))
    if out or not ships:
        return out
    return [Flag("inbound", "fine", "Inbound shipments", f"{len(ships)} open", "", "none stuck or in error")]


def easy_ship_flags(section: dict, history: list[dict]) -> list[Flag]:
    from datetime import datetime

    orders = section.get("orders") or []
    now = datetime.fromisoformat(section["now_utc"]) if section.get("now_utc") else None
    overdue = due = 0
    if now:
        for o in orders:
            ts = o.get("latest_ship_date_utc")
            if not ts:
                continue
            when = datetime.fromisoformat(ts)
            if when < now:
                overdue += 1
            elif (when - now).total_seconds() <= 24 * 3600:
                due += 1
    out: list[Flag] = []
    if overdue or due:
        out.append(Flag("easy_ship", "action", "Easy Ship orders to ship today",
                        f"{overdue} past ship-by, {due} due within 24 h, {len(orders)} unshipped in all",
                        "", "late shipments hurt the late shipment rate", "Pack and hand over today"))
    past = [len(sec.get("orders") or []) for sec in _past(history, "easy_ship")[:7]]
    if past:
        avg = sum(past) / len(past)
        if avg > 0 and len(orders) > BACKLOG_JUMP * avg:
            out.append(Flag("easy_ship", "off", "Easy Ship backlog building up", f"{len(orders)} unshipped",
                            f"7-day average {avg:.0f}", f"over {BACKLOG_JUMP:g}× the usual backlog",
                            "Check packing capacity and stuck orders"))
    if out:
        return out
    return [Flag("easy_ship", "fine", "Easy Ship", f"{len(orders)} unshipped", "", "nothing overdue")]


def returns_flags(section: dict, history: list[dict]) -> list[Flag]:
    rows = section.get("rows") or []
    units = section.get("units_30d") or {}
    by_asin: dict[str, dict] = {}
    for r in rows:
        a = by_asin.setdefault(r.get("asin"), {"qty": 0, "title": r.get("title"), "bad": set()})
        a["qty"] += int(r.get("qty") or 0)
        reason = (r.get("reason") or "").upper()
        if reason in RETURNS_BAD_REASONS:
            a["bad"].add(reason)
    high, bad = [], []
    for asin, a in by_asin.items():
        weekly = int(units.get(asin) or 0) * 7 / 30
        rate = a["qty"] / weekly if weekly else None
        name = short_name(a["title"], asin)
        if a["qty"] >= RETURNS_QTY and (rate is None or rate > RETURNS_RATE):
            pct = f"{rate * 100:.0f}% of a week's sales" if rate is not None else "no FBA sales in 30 days"
            high.append((a["qty"], f"{name} ({asin}) {a['qty']} returns, {pct}"))
        if a["bad"]:
            bad.append((a["qty"], f"{name} ({asin}): {', '.join(sorted(a['bad'])).lower().replace('_', ' ')}"))
    out: list[Flag] = []
    if high:
        out.append(Flag("returns", "action", f"{len(high)} product{'' if len(high) == 1 else 's'} with high returns this week",
                        _listing(high), "returns in 7 days vs an average week's FBA sales",
                        f"{RETURNS_QTY}+ returns and over {RETURNS_RATE * 100:g}% of weekly sales",
                        "Read the return comments; check the batch and packaging"))
    if bad:
        out.append(Flag("returns", "off", f"{len(bad)} product{'' if len(bad) == 1 else 's'} returned for quality reasons",
                        _listing(bad), "last 7 days", "defective / not as described / damaged returns",
                        "Check the batch for quality issues"))
    if out:
        return out
    return [Flag("returns", "fine", "Returns", f"{sum(a['qty'] for a in by_asin.values())} in 7 days", "",
                 "no product above the return limits")]


def feedback_flags(section: dict, history: list[dict]) -> list[Flag]:
    rows = [r for r in section.get("rows") or [] if int(r.get("rating") or 5) <= 2]
    past = _past(history, "feedback")
    if past:
        seen = {r.get("order_id") for sec in past for r in sec.get("rows") or []}
        new = [r for r in rows if r.get("order_id") not in seen]
    else:
        as_of = section.get("as_of") or max((r.get("date") for r in section.get("rows") or []), default=None)
        if not as_of:
            return []
        cutoff = (_day(as_of) - timedelta(days=FEEDBACK_FIRST_RUN_DAYS)).isoformat()
        new = [r for r in rows if (r.get("date") or "") >= cutoff]
    out = [Flag("feedback", "action", f"New {r.get('rating')}★ seller feedback on order {r.get('order_id')}",
                f"{r.get('rating')}★ on {r.get('date')}", (r.get("comment") or "")[:120],
                "negative feedback lowers the feedback rating",
                "Reply to the buyer; request removal if it is about the product or delivery by Amazon")
           for r in new]
    if out:
        return out
    return [Flag("feedback", "fine", "Seller feedback", "no new 1–2★", "", "nothing new")]


def health_flags(section: dict, history: list[dict]) -> list[Flag]:
    out: list[Flag] = []

    def rate(key, label, limit, worse_if_above=True):
        v = section.get(key)
        if v is None:
            return
        bad = v >= limit if worse_if_above else v < limit
        if bad:
            sev = "action" if worse_if_above else "off"
            out.append(Flag("health", sev, f"{label} {v * 100:.2f}%", f"{v * 100:.2f}%",
                            f"limit {limit * 100:g}%", f"{label} outside Amazon's target",
                            "Open Account Health and fix the orders behind it"))

    rate("odr", "Order defect rate", ODR_MAX)
    rate("late_shipment", "Late shipment rate", LATE_MAX)
    rate("cancellation", "Cancellation rate", CANCEL_MAX)
    rate("valid_tracking", "Valid tracking rate", VTR_MIN, worse_if_above=False)
    past = _past(history, "health")
    before = (past[0].get("violations") or {}) if past else {}
    for name, count in (section.get("violations") or {}).items():
        if int(count or 0) > int(before.get(name) or 0):
            out.append(Flag("health", "action", f"New policy issue: {name}", f"{count} open",
                            f"{int(before.get(name) or 0)} before", "a new Account Health violation",
                            "Open Account Health and respond"))
    if out:
        return out
    return [Flag("health", "fine", "Account health", "all metrics within target", "", "")]


def listings_flags(section: dict, history: list[dict]) -> list[Flag]:
    rows = section.get("suppressed") or []
    if not rows:
        return [Flag("listings", "fine", "Listings", "none suppressed", "", "")]
    names = ", ".join(f"{r.get('sku')} ({r.get('reason') or 'no reason given'})" for r in rows[:5])
    return [Flag("listings", "action", "Suppressed listings", f"{len(rows)} suppressed", names,
                 "suppressed listings cannot sell", "Fix them in Manage All Inventory → Suppressed")]


def shiprocket_flags(section: dict, history: list[dict]) -> list[Flag]:
    out: list[Flag] = []
    un = section.get("unassigned_24h") or []
    pend = section.get("pickup_pending_48h") or []
    ndr = int(section.get("ndr_open") or 0)
    if un:
        out.append(Flag("shiprocket", "action", "Shiprocket orders with no courier", f"{len(un)} unassigned over 24 h",
                        ", ".join(map(str, un[:8])), "orders waiting without a courier", "Assign a courier"))
    if pend:
        out.append(Flag("shiprocket", "action", "Shiprocket pickups not done", f"{len(pend)} pending over 48 h",
                        ", ".join(map(str, pend[:8])), "courier hasn't picked up", "Escalate the pickup or reassign"))
    if ndr:
        out.append(Flag("shiprocket", "action", "Shiprocket NDRs open", f"{ndr} open", "",
                        "failed deliveries waiting for a decision", "Re-attempt or confirm RTO"))
    rto_y, avg = int(section.get("rto_y") or 0), float(section.get("rto_7d_avg") or 0)
    if rto_y >= SHIPROCKET_RTO_MIN and rto_y > SHIPROCKET_RTO_JUMP * avg:
        out.append(Flag("shiprocket", "off", "More RTOs than usual", f"{rto_y} yesterday", f"7-day average {avg:.1f}",
                        "returns to origin rising", "Check which courier and pincodes"))
    if out:
        return out
    return [Flag("shiprocket", "fine", "Shiprocket", "no stuck orders", "", "")]


def shopify_flags(section: dict, history: list[dict]) -> list[Flag]:
    out: list[Flag] = []
    days = sorted(section.get("days") or [], key=lambda d: d["date"])
    if len(days) >= 2:
        y = float(days[-1].get("revenue") or 0)
        prev = [float(d.get("revenue") or 0) for d in days[-8:-1]]
        avg = sum(prev) / len(prev)
        if avg > 0 and (y - avg) / avg <= -SHOPIFY_DROP:
            out.append(Flag("shopify", "off", f"Shopify sales down {_pct((y - avg) / avg)}", f"{format_inr(y)} yesterday",
                            f"7-day average {format_inr(avg)}", f"over {_pct(SHOPIFY_DROP)} below average",
                            "Check Meta ads delivery and out-of-stock products"))
    for p in section.get("oos_with_sales") or []:
        out.append(Flag("shopify", "action", f"{p.get('title')} out of stock on Shopify", "0 in stock",
                        f"{p.get('units_30d')} sold in 30 days", "selling product unavailable", "Restock it on Shopify"))
    if out or not days:
        return out
    return [Flag("shopify", "fine", "Shopify", f"{format_inr(float(days[-1].get('revenue') or 0))} yesterday", "", "")]


AREAS = ("sales", "asins", "stock", "inbound", "easy_ship", "ads", "returns", "feedback", "health",
         "listings", "shiprocket", "shopify")
AREA_NAMES = {"sales": "Sales", "asins": "Top ASINs", "stock": "FBA stock", "inbound": "Inbound shipments",
              "easy_ship": "Easy Ship", "ads": "Ads", "returns": "Returns", "feedback": "Seller feedback",
              "health": "Account health", "listings": "Listings", "shiprocket": "Shiprocket", "shopify": "Shopify"}
_RULES = {
    "sales": lambda s, h: sales_flags(s), "asins": lambda s, h: asin_flags(s), "ads": lambda s, h: ads_flags(s),
    "stock": stock_flags, "inbound": inbound_flags, "easy_ship": easy_ship_flags, "returns": returns_flags,
    "feedback": feedback_flags, "health": health_flags, "listings": listings_flags,
    "shiprocket": shiprocket_flags, "shopify": shopify_flags,
}
_RANK = {"action": 0, "off": 1, "fine": 2}


def evaluate(snapshot: dict, history: list[dict]) -> list[Flag]:
    """Every area's flags, actions first, then off, then fine; area order kept within each."""
    sections = snapshot.get("sections") or {}
    flags: list[Flag] = []
    for area in AREAS:
        sec = sections.get(area)
        if sec is None:
            continue
        if "error" in sec:
            flags.append(Flag(area, "off", f"{AREA_NAMES[area]}: couldn't fetch", "", "", str(sec["error"])))
            continue
        flags.extend(_RULES[area](sec, history))
    return sorted(flags, key=lambda f: _RANK[f.severity])
