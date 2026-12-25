"""Ideal FBA cushion (owner, 25 Dec 2026: "yes lets do A and C").

A: safety days at FBA on top of the lead time, per product, default 7.
C: the daily rate is the HIGHER of the 7-day and 30-day rates, so stock follows growth at once.
Design: docs/superpowers/specs/2026-12-25-ideal-fba-cushion-design.md
"""
from pathlib import Path

import pytest

from app.projections import logic

pytestmark = pytest.mark.regression
ROOT = Path(__file__).resolve().parent.parent
S = {**logic.DEFAULT_SETTINGS, "global_growth_rate": 0.0}


def row(**kw):
    """Lead 5/2/10/5 = 22 d, buffer 9.1 d. Overall 3,000 kg/30d, 840/7d; Amazon 1,800/30d, 490/7d."""
    return {"kg_30d": 3000.0, "kg_7d": 840.0, "amazon_kg_30d": 1800.0, "amazon_kg_7d": 490.0,
            "seasonal_impact": 1.0, "supplier_to_wh": 5, "packing": 2, "wh_to_ixd": 10,
            "ixd_to_fba": 5, "safety_days": 7, **kw}


# ── C: the higher rate ─────────────────────────────────────────────────────────────────────────

def test_a_rising_week_sets_the_rate():
    assert logic.daily_rate(3000.0, 840.0) == pytest.approx(120.0)      # 7d 120 beats 30d 100


def test_a_quiet_week_never_pulls_the_rate_below_the_30_day_one():
    assert logic.daily_rate(3000.0, 350.0) == pytest.approx(100.0)      # 7d 50, 30d 100
    assert logic.daily_rate(3000.0, 0.0) == pytest.approx(100.0)


def test_no_7_day_figure_is_the_30_day_rate_and_no_30_day_figure_is_unknown():
    assert logic.daily_rate(3000.0, None) == pytest.approx(100.0)
    assert logic.daily_rate(None, 840.0) is None


def test_the_7_day_weight_setting_is_gone():
    assert "seven_day_weight" not in logic.DEFAULT_SETTINGS
    assert "seven_day_weight" not in logic.settings_or_default({"seven_day_weight": 0.7})


# ── A: safety days ────────────────────────────────────────────────────────────────────────────

def test_safety_days_are_an_edit_of_whole_days_from_0_to_60_default_7():
    assert "safety_days" in logic.EDITABLE
    assert logic.GLOBAL_DEFAULTS["safety_days"] == 7
    assert logic.edit_error("safety_days", 0) is None and logic.edit_error("safety_days", 60) is None
    assert logic.edit_error("safety_days", 61) and logic.edit_error("safety_days", -1)
    assert logic.edit_error("safety_days", 2.5)


def test_ideal_fba_is_amazon_rate_times_lead_plus_safety_days():
    out = logic.compute(row(), S)
    assert out["amazon_daily_rate"] == pytest.approx(70.0)              # 490/7 = 70 beats 60
    assert out["ideal_fba"] == pytest.approx(70 * (22 + 7), abs=0.1)    # 2,030 kg


def test_total_adds_the_same_safety_kg_so_ideal_wh_is_unchanged():
    out = logic.compute(row(), S)
    no_safety = logic.compute(row(safety_days=0), S)
    assert out["total_stock"] == pytest.approx(120 * (22 + 9.1) + 70 * 7, abs=0.1)
    assert out["total_stock"] - no_safety["total_stock"] == pytest.approx(70 * 7, abs=0.1)
    assert out["ideal_wh"] == pytest.approx(no_safety["ideal_wh"], abs=0.1)


def test_cover_days_include_the_safety_days():
    assert logic.compute(row(), S)["cover_days"] == pytest.approx(22 + 9.1 + 7)


def test_a_row_without_safety_days_uses_the_default():
    r = row()
    del r["safety_days"]
    assert logic.compute(r, S)["ideal_fba"] == pytest.approx(70 * 29, abs=0.1)


def test_uplift_scales_the_safety_stock_too():
    out = logic.compute(row(seasonal_impact=2.0), {**S, "global_growth_rate": 0.5})
    assert out["ideal_fba"] == pytest.approx(70 * 3.0 * 29, abs=0.1)


# ── screen and storage ────────────────────────────────────────────────────────────────────────

def test_safety_days_are_a_column_in_the_lead_group_and_the_weight_box_is_gone():
    page = (ROOT / "templates" / "projections.html").read_text(encoding="utf-8")
    assert '["safety_days", "Safety (d)", "num edit lead"]' in page
    assert 'concat(LEGS.map(l => l[0]), ["safety_days"])' in page
    assert "seven_day_weight" not in page


def test_the_model_and_a_migration_carry_the_column():
    from app.models import ProjectionRow
    assert "safety_days" in ProjectionRow.__table__.columns
    migrations = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "alembic" / "versions").glob("*.py"))
    assert '"safety_days"' in migrations
    assert 'cols("projection_row")' in (ROOT / "deploy" / "update-ec2.sh").read_text(encoding="utf-8")
    assert '"safety_days" in cols("projection_row")' in (ROOT / "deploy" / "update-ec2.sh").read_text(encoding="utf-8")
