"""Morning brief rules for operations: stock, inbound, Easy Ship, returns, feedback, account health,
listings, Shiprocket, Shopify, and the `evaluate` entry point that orders them."""
from datetime import date, timedelta

from app.brief.rules import (
    easy_ship_flags, evaluate, feedback_flags, health_flags, inbound_flags, listings_flags,
    returns_flags, shiprocket_flags, shopify_flags, stock_flags,
)

TODAY = date(2026, 11, 20)


def _d(n: int) -> str:
    return (TODAY - timedelta(days=n)).isoformat()


def _snap(n: int, **sections) -> dict:
    return {"date": _d(n), "sections": sections}


def _sev(flags, severity):
    return [f for f in flags if f.severity == severity]


def _sku(**kw):
    base = {"sku": "S1", "asin": "B01", "title": "Chana Sattu 1 kg", "fulfillable": 0, "inbound": 0, "units_30d": 0}
    return {**base, **kw}


# ─── stock ───────────────────────────────────────────────────────────────────


def test_stock_low_cover_is_action():
    flags = stock_flags({"skus": [_sku(fulfillable=40, inbound=0, units_30d=150)]}, [])
    actions = _sev(flags, "action")
    assert len(actions) == 1
    assert "8 days" in actions[0].figure


def test_stock_with_inbound_ok():
    flags = stock_flags({"skus": [_sku(fulfillable=40, inbound=400, units_30d=150)]}, [])
    assert _sev(flags, "action") == []


def test_stock_out_with_sales_is_action():
    flags = stock_flags({"skus": [_sku(fulfillable=0, inbound=0, units_30d=12)]}, [])
    actions = _sev(flags, "action")
    assert len(actions) == 1
    assert "out of stock" in actions[0].title


def test_stock_no_sales_no_flag():
    flags = stock_flags({"skus": [_sku(fulfillable=0, units_30d=0)]}, [])
    assert _sev(flags, "action") == [] and _sev(flags, "off") == []


def test_stock_flex_placeholder_not_excess():
    flags = stock_flags({"skus": [_sku(sku="1kg cs flex", fulfillable=999, units_30d=1)]}, [])
    assert _sev(flags, "off") == [] and _sev(flags, "action") == []


def test_stock_oos_with_flex_backup_is_off():
    flags = stock_flags({"skus": [_sku(sku="1kg cs FBA", fulfillable=0, units_30d=50),
                                  _sku(sku="1kg cs flex", fulfillable=999, units_30d=3)]}, [])
    assert _sev(flags, "action") == []
    offs = _sev(flags, "off")
    assert len(offs) == 1 and "Flex" in offs[0].title


def test_stock_tiny_seller_oos_ignored():
    assert [f.severity for f in stock_flags({"skus": [_sku(fulfillable=0, units_30d=2)]}, [])] == ["fine"]


def test_stock_duplicate_skus_same_asin_pooled():
    flags = stock_flags({"skus": [_sku(sku="old FBA", fulfillable=0, units_30d=172),
                                  _sku(sku="new FBA", fulfillable=200, units_30d=2)]}, [])
    assert _sev(flags, "action") == []          # 200 units for ~174 a month = 34 days


def test_stock_out_grouped_into_one_action():
    skus = [_sku(sku=f"S{i}", asin=f"B0{i}", title=f"P{i}", fulfillable=0, units_30d=10 * (i + 1)) for i in range(3)]
    actions = _sev(stock_flags({"skus": skus}, []), "action")
    assert len(actions) == 1
    assert actions[0].title.startswith("3 ") and "out of stock" in actions[0].title
    assert actions[0].figure.index("P2") < actions[0].figure.index("P0")    # biggest seller first


def test_stock_small_excess_not_flagged():
    assert [f.severity for f in stock_flags({"skus": [_sku(fulfillable=27, units_30d=1)]}, [])] == ["fine"]


def test_stock_watch_and_excess_are_off():
    flags = stock_flags({"skus": [_sku(sku="W", asin="BW", fulfillable=90, units_30d=150),      # 18 days
                                  _sku(sku="X", asin="BX", fulfillable=500, units_30d=30)]}, [])  # 500 days
    offs = _sev(flags, "off")
    assert len(offs) == 2


# ─── inbound ─────────────────────────────────────────────────────────────────


def test_inbound_error_is_action():
    flags = inbound_flags({"shipments": [{"id": "FBA1", "name": "Nov ship", "status": "ERROR"}]}, [])
    assert len(_sev(flags, "action")) == 1


def test_inbound_stuck_shipped():
    ship = {"id": "FBA2", "name": "Oct ship", "status": "SHIPPED"}
    history = [_snap(n, inbound={"shipments": [ship]}) for n in range(1, 12)]  # 1..11 days ago, newest first
    flags = inbound_flags({"shipments": [ship]}, history)
    actions = _sev(flags, "action")
    assert len(actions) == 1
    assert "11 days" in actions[0].title


def test_inbound_recently_shipped_not_flagged():
    ship = {"id": "FBA3", "name": "New", "status": "SHIPPED"}
    history = [_snap(n, inbound={"shipments": [ship]}) for n in range(1, 4)]
    assert _sev(inbound_flags({"shipments": [ship]}, history), "action") == []


# ─── Easy Ship ───────────────────────────────────────────────────────────────


def test_easy_ship_overdue_is_action():
    now = "2026-11-20T01:30:00+00:00"
    orders = [
        {"id": "o1", "latest_ship_date_utc": "2026-11-19T18:29:00+00:00", "status": "Unshipped"},
        {"id": "o2", "latest_ship_date_utc": "2026-11-18T18:29:00+00:00", "status": "Unshipped"},
        {"id": "o3", "latest_ship_date_utc": "2026-11-23T18:29:00+00:00", "status": "Unshipped"},
    ]
    actions = _sev(easy_ship_flags({"orders": orders, "now_utc": now}, []), "action")
    assert len(actions) == 1
    assert "2" in actions[0].figure


def test_easy_ship_backlog_jump_is_off():
    now = "2026-11-20T01:30:00+00:00"
    later = "2026-11-25T18:29:00+00:00"
    today = {"orders": [{"id": f"o{i}", "latest_ship_date_utc": later, "status": "Unshipped"} for i in range(30)],
             "now_utc": now}
    history = [_snap(n, easy_ship={"orders": [{"id": "x"}] * 10, "now_utc": now}) for n in range(1, 8)]
    offs = _sev(easy_ship_flags(today, history), "off")
    assert len(offs) == 1


# ─── returns ─────────────────────────────────────────────────────────────────


def test_returns_rate_is_action():
    rows = [{"asin": "B01", "title": "Jau Sattu", "qty": 1, "reason": "UNWANTED_ITEM"},
            {"asin": "B01", "title": "Jau Sattu", "qty": 2, "reason": "NO_REASON_GIVEN"}]
    actions = _sev(returns_flags({"rows": rows, "units_30d": {"B01": 86}}, []), "action")  # ~20 a week
    assert len(actions) == 1
    assert "Jau Sattu" in actions[0].figure


def test_returns_bad_reason_is_off():
    rows = [{"asin": "B02", "title": "Makhana", "qty": 1, "reason": "DEFECTIVE"}]
    flags = returns_flags({"rows": rows, "units_30d": {"B02": 214}}, [])
    assert _sev(flags, "action") == []
    offs = _sev(flags, "off")
    assert len(offs) == 1 and "B02" in offs[0].figure


def test_single_return_on_small_seller_not_action():
    rows = [{"asin": "B03", "title": "Ragi", "qty": 1, "reason": "UNWANTED_ITEM"}]
    assert _sev(returns_flags({"rows": rows, "units_30d": {"B03": 21}}, []), "action") == []


def test_returns_few_on_big_seller_not_action():
    rows = [{"asin": "B04", "title": "Chana Sattu 1 kg", "qty": 4, "reason": "UNWANTED_ITEM"}]
    assert _sev(returns_flags({"rows": rows, "units_30d": {"B04": 236}}, []), "action") == []   # 7% of ~55 a week


def test_returns_grouped_into_one_action():
    rows = [{"asin": a, "title": a, "qty": 3, "reason": "UNWANTED_ITEM"} for a in ("B05", "B06")]
    actions = _sev(returns_flags({"rows": rows, "units_30d": {"B05": 30, "B06": 40}}, []), "action")
    assert len(actions) == 1 and "2 products" in actions[0].title


# ─── feedback ────────────────────────────────────────────────────────────────


def test_feedback_new_negative_is_action():
    history = [_snap(1, feedback={"rows": [{"order_id": "A", "date": _d(5), "rating": 1, "comment": "bad"}],
                                  "as_of": _d(1)})]
    today = {"rows": [{"order_id": "A", "date": _d(5), "rating": 1, "comment": "bad"},
                      {"order_id": "B", "date": _d(1), "rating": 2, "comment": "late"}], "as_of": _d(0)}
    actions = _sev(feedback_flags(today, history), "action")
    assert len(actions) == 1
    assert "B" in actions[0].title and "A" not in actions[0].title.replace("Amazon", "")


def test_no_history_no_new_flags():
    fb = {"rows": [{"order_id": "OLD", "date": _d(10), "rating": 1, "comment": "x"},
                   {"order_id": "NEW", "date": _d(1), "rating": 1, "comment": "y"}], "as_of": _d(0)}
    actions = _sev(feedback_flags(fb, []), "action")
    assert len(actions) == 1 and "NEW" in actions[0].title

    li = {"suppressed": [{"sku": "S1", "asin": "B01", "reason": "Missing image"},
                         {"sku": "S2", "asin": "B02", "reason": "Pricing"}]}
    actions = _sev(listings_flags(li, []), "action")
    assert len(actions) == 1 and "2" in actions[0].figure


# ─── account health ──────────────────────────────────────────────────────────


def _health(**kw):
    return {"odr": None, "late_shipment": None, "cancellation": None, "valid_tracking": None, "violations": {}, **kw}


def test_health_odr_breach_is_action():
    assert len(_sev(health_flags(_health(odr=0.009), []), "action")) == 1
    assert _sev(health_flags(_health(odr=0.004), []), "action") == []


def test_health_new_violation_only_when_count_rises():
    history = [_snap(1, health=_health(violations={"listingPolicy": 1}))]
    assert _sev(health_flags(_health(violations={"listingPolicy": 1}), history), "action") == []
    assert len(_sev(health_flags(_health(violations={"listingPolicy": 2}), history), "action")) == 1


# ─── Shiprocket and Shopify ──────────────────────────────────────────────────


def test_shiprocket_unassigned_is_action():
    sr = {"unassigned_24h": ["5066", "5078"], "pickup_pending_48h": [], "ndr_open": 0, "rto_y": 0, "rto_7d_avg": 0.0}
    actions = _sev(shiprocket_flags(sr, []), "action")
    assert len(actions) == 1 and "2" in actions[0].figure


def test_shopify_drop_and_oos():
    days = [{"date": _d(n), "revenue": 10000.0} for n in range(8, 1, -1)] + [{"date": _d(1), "revenue": 5000.0}]
    sh = {"days": days, "oos_with_sales": [{"title": "ABC Sattu 500 g", "units_30d": 14}]}
    flags = shopify_flags(sh, [])
    assert len(_sev(flags, "off")) == 1
    actions = _sev(flags, "action")
    assert len(actions) == 1 and "ABC Sattu" in actions[0].title


# ─── evaluate ────────────────────────────────────────────────────────────────


def test_evaluate_orders_and_errors():
    sales_days = [{"date": _d(n), "revenue": 30000.0, "units": 10, "orders": 9} for n in range(29, 0, -1)]
    snapshot = {"date": _d(0), "sections": {
        "sales": {"days": sales_days},
        "ads": {"error": "quota"},
        "stock": {"skus": [_sku(fulfillable=0, units_30d=30)]},
    }}
    flags = evaluate(snapshot, [])
    sev = [f.severity for f in flags]
    assert sev == sorted(sev, key=["action", "off", "fine"].index)
    assert flags[0].severity == "action" and flags[0].area == "stock"
    err = [f for f in flags if f.title == "Ads: couldn't fetch"]
    assert len(err) == 1 and err[0].severity == "off" and err[0].reason == "quota"
    assert flags[-1].severity == "fine"
