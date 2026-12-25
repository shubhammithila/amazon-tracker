"""Ideal FBA reads Amazon sales only; the stock to hold reads every channel (owner, 25 Dec 2026).

"the ideal fba will be based on only amazon sales. ideal wh or total stock to purchase or total
stock to hold will be based on overall sales." Flipkart and website orders ship from the warehouse
(MCF off since 11 Dec), so FBA holds Amazon's lead time only and the warehouse holds the rest.
"""
import pytest

from app.projections import logic, service

pytestmark = pytest.mark.regression
S = {**logic.DEFAULT_SETTINGS, "global_growth_rate": 0.0}


def row(**kw):
    """Lead 5/2/10/5 = 22 days, buffer 9.1 days, no safety days. 3,000 kg/30d overall, 1,800 on Amazon."""
    return {"kg_30d": 3000.0, "kg_7d": 700.0, "amazon_kg_30d": 1800.0, "amazon_kg_7d": 420.0,
            "seasonal_impact": 1.0, "supplier_to_wh": 5, "packing": 2, "wh_to_ixd": 10,
            "ixd_to_fba": 5, "safety_days": 0, **kw}


def test_ideal_fba_is_amazon_daily_kg_times_the_lead_time():
    out = logic.compute(row(), S)
    amazon_daily = max(420 / 7, 1800 / 30)                     # 60 kg/day
    assert out["amazon_daily_rate"] == pytest.approx(amazon_daily)
    assert out["ideal_fba"] == pytest.approx(amazon_daily * 22, abs=0.1)


def test_total_to_hold_is_all_channel_daily_kg_times_lead_plus_buffer():
    out = logic.compute(row(), S)
    daily = max(700 / 7, 3000 / 30)                            # 100 kg/day
    assert out["daily_rate"] == pytest.approx(daily)
    assert out["total_stock"] == pytest.approx(daily * (22 + 9.1), abs=0.1)


def test_ideal_wh_is_what_the_total_leaves_after_fba():
    out = logic.compute(row(), S)
    assert out["ideal_wh"] == pytest.approx(out["total_stock"] - out["ideal_fba"], abs=0.1)
    assert out["ideal_wh"] > logic.compute(row(amazon_kg_30d=3000.0, amazon_kg_7d=700.0), S)["ideal_wh"]


def test_amazon_only_product_matches_the_old_split():
    out = logic.compute(row(amazon_kg_30d=3000.0, amazon_kg_7d=700.0), S)
    assert out["ideal_fba"] == pytest.approx(100 * 22, abs=0.1)
    assert out["ideal_wh"] == pytest.approx(100 * 9.1, abs=0.1)


def test_no_amazon_figure_falls_back_to_all_channels():
    out = logic.compute(row(amazon_kg_30d=None, amazon_kg_7d=None), S)
    assert out["ideal_fba"] == pytest.approx(100 * 22, abs=0.1)


def test_no_amazon_sales_at_all_means_nothing_at_fba():
    out = logic.compute(row(amazon_kg_30d=0.0, amazon_kg_7d=0.0), S)
    assert out["ideal_fba"] == 0
    assert out["ideal_wh"] == pytest.approx(out["total_stock"], abs=0.1)


def size(asin, weight, amazon_units, total_units):
    return {"asin": asin, "weight": weight, "units_ordered": total_units,
            "weight_ordered_kg": round(total_units * weight, 3) if weight else None,
            "by_channel": {"amazon": {"units_ordered": amazon_units}}}


def test_amazon_kg_is_amazon_units_times_pack_weight_per_size():
    parent = {"sizes": [size("A", 1.0, 30, 50), size("B", 0.5, 10, 10)]}
    assert service.amazon_kg(parent) == pytest.approx(35.0)


def test_amazon_kg_skips_unknown_pack_weights_and_is_none_when_all_unknown():
    assert service.amazon_kg({"sizes": [size("A", 1.0, 30, 50), size("B", 0, 10, 10)]}) == 30.0
    assert service.amazon_kg({"sizes": [size("B", 0, 10, 10)]}) is None


def test_a_size_without_a_channel_split_is_all_amazon():
    s = size("A", 1.0, 0, 40)
    del s["by_channel"]
    assert service.amazon_kg({"sizes": [s]}) == 40.0


def test_the_plan_splits_fba_across_sizes_by_amazon_units_only():
    """Owner, 26 Dec: "Yes, Amazon sales only". Ideal FBA is Amazon's, so its split across pack sizes
    (and the under-10-units rule, and Sales (30d) on the plan) reads Amazon units, not website ones."""
    parent = {"parent_asin": "P1", "product": "ABC Sattu", "weight_ordered_kg": 60.0, "sizes": [
        {"asin": "A1KG", "weight": 1.0, "units": 50, "product": "ABC Sattu", "active": True,
         "by_channel": {"amazon": {"units": 10, "units_ordered": 10}}},
        {"asin": "A500", "weight": 0.5, "units": 20, "product": "ABC Sattu", "active": True},
    ]}
    rows = service._rows({"parents": [parent]}, None, [], {}, logic.settings_or_default({}))
    units = {s["asin"]: s["units_30d"] for s in rows[0]["sizes"]}
    assert units == {"A1KG": 10, "A500": 20}       # a size with no channel split sold only on Amazon
