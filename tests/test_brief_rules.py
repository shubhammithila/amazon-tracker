"""Morning brief rules: sales, top ASINs and ads. Pure functions over section dicts; no clock, no I/O."""
from datetime import date, timedelta

from app.brief.rules import Flag, ads_flags, asin_flags, format_inr, sales_flags

Y = date(2026, 11, 19)  # a Thursday: "yesterday" in every fixture


def _d(n: int) -> str:
    return (Y - timedelta(days=n)).isoformat()


def _sales(y_revenue: float, thursday_revenue: float, other: float = 25000.0) -> dict:
    days = []
    for n in range(28, -1, -1):  # 29 days ending yesterday, ascending
        rev = y_revenue if n == 0 else thursday_revenue if n % 7 == 0 else other
        days.append({"date": _d(n), "revenue": rev, "units": 10, "orders": 9})
    return {"days": days}


def _only(flags, severity):
    return [f for f in flags if f.severity == severity]


# ─── format_inr ──────────────────────────────────────────────────────────────


def test_format_inr():
    assert format_inr(395297) == "₹3,95,297"
    assert format_inr(12908.51) == "₹12,909"
    assert format_inr(999) == "₹999"
    assert format_inr(0) == "₹0"
    assert format_inr(-1500) == "-₹1,500"


def test_flag_to_dict_round_trips_fields():
    f = Flag(area="sales", severity="off", title="t", figure="f", compare="c", reason="r")
    assert f.to_dict() == {"area": "sales", "severity": "off", "title": "t", "figure": "f",
                           "compare": "c", "reason": "r", "action": None}


# ─── sales ───────────────────────────────────────────────────────────────────


def test_sales_drop_flags_off():
    flags = sales_flags(_sales(20000, 30000))
    assert len(flags) == 1
    f = flags[0]
    assert (f.area, f.severity) == ("sales", "off")
    assert "₹20,000" in f.figure
    assert "₹30,000" in f.compare
    assert "33%" in f.reason


def test_sales_spike_flags_off():
    flags = sales_flags(_sales(45000, 30000))
    assert [f.severity for f in flags] == ["off"]
    assert "50%" in flags[0].reason


def test_sales_normal_is_fine():
    flags = sales_flags(_sales(29000, 30000))
    assert [f.severity for f in flags] == ["fine"]


def test_sales_zero_baseline_no_flag():
    flags = sales_flags(_sales(5000, 0))
    assert [f.severity for f in flags] == ["fine"]


def test_sales_empty_section_no_flags():
    assert sales_flags({"days": []}) == []


# ─── top ASINs ───────────────────────────────────────────────────────────────


def _asins(units: dict, traffic: dict | None = None) -> dict:
    return {"units": units, "titles": {a: f"Product {a}" for a in units}, "traffic": traffic or {}}


def test_asin_stopped_selling_is_action():
    seller = {_d(n): 4 for n in range(1, 8) if n != 3}  # 6 of the 7 days before yesterday
    seller[_d(0)] = 0
    flags = asin_flags(_asins({"B0SELLER": seller}))
    actions = _only(flags, "action")
    assert len(actions) == 1
    assert "Product B0SELLER" in actions[0].title


def test_asin_occasional_seller_not_flagged():
    sparse = {_d(2): 3, _d(5): 2, _d(0): 0}  # sold on 2 of the 7 days: not a regular seller
    assert _only(asin_flags(_asins({"B0SPARSE": sparse})), "action") == []


def test_asin_outside_top_20_not_flagged():
    units = {f"B0TOP{i:02d}": {_d(n): 50 for n in range(0, 8)} for i in range(20)}
    units["B0SMALL"] = {**{_d(n): 1 for n in range(1, 8)}, _d(0): 0}
    assert _only(asin_flags(_asins(units)), "action") == []


def test_asin_traffic_drop_is_off():
    units = {"B0T": {_d(n): 5 for n in range(0, 8)}}
    traffic = {"B0T": {"sessions_y": 60, "sessions_7d_avg": 100.0, "cvr_y": 0.1, "cvr_7d": 0.1}}
    offs = _only(asin_flags(_asins(units, traffic)), "off")
    assert len(offs) == 1
    assert "40%" in offs[0].reason


def test_asin_all_normal_is_fine():
    units = {"B0T": {_d(n): 5 for n in range(0, 8)}}
    traffic = {"B0T": {"sessions_y": 100, "sessions_7d_avg": 100.0, "cvr_y": 0.1, "cvr_7d": 0.1}}
    assert [f.severity for f in asin_flags(_asins(units, traffic))] == ["fine"]


# ─── ads ─────────────────────────────────────────────────────────────────────


def _camp(cid, days, *, budget=None, kind="SP"):
    return {"id": cid, "name": f"Campaign {cid}", "type": kind, "daily_budget": budget, "days": days}


def _flat(cost, sales):
    return {_d(n): {"cost": cost, "sales": sales} for n in range(0, 8)}


def test_ads_waste_campaign_is_action():
    waste = {_d(n): {"cost": 650 / 7, "sales": 0.0} for n in range(0, 7)}
    waste[_d(7)] = {"cost": 0.0, "sales": 0.0}
    healthy = _flat(1000, 6000)
    flags = ads_flags({"campaigns": [_camp("W", waste), _camp("H", healthy)]})
    actions = _only(flags, "action")
    assert len(actions) == 1
    assert "Campaign W" in actions[0].title
    assert "₹650" in actions[0].figure
    assert "pause" in actions[0].action.lower() or "review" in actions[0].action.lower()


def test_ads_low_account_roas_is_action():
    days = _flat(1000, 6000)
    days[_d(0)] = {"cost": 11846, "sales": 12908}
    actions = _only(ads_flags({"campaigns": [_camp("A", days)]}), "action")
    assert any("1.09" in f.figure for f in actions)


def test_ads_capped_high_roas_is_off():
    days = _flat(500, 2500)
    days[_d(0)] = {"cost": 980, "sales": 5000}
    offs = _only(ads_flags({"campaigns": [_camp("C", days, budget=1000)]}), "off")
    capped = [f for f in offs if "budget" in (f.action or "").lower()]
    assert len(capped) == 1
    assert "Campaign C" in capped[0].title


def test_ads_spend_jump_is_off():
    days = _flat(400, 2400)
    days[_d(0)] = {"cost": 700, "sales": 4200}
    offs = _only(ads_flags({"campaigns": [_camp("J", days)]}), "off")
    assert any("Campaign J" in f.title and "75%" in f.reason for f in offs)


def test_ads_healthy_is_fine():
    flags = ads_flags({"campaigns": [_camp("H", _flat(1000, 6000))]})
    assert [f.severity for f in flags] == ["fine"]
