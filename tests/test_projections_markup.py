"""Markup is GONE from Projections (25 Dec 2026).

Asked for as *"the markup thing in projection we can remove as i was earlier using it to mark up channel
sales as there was no fk or website data"*. The 30- and 7-day kilograms now come from the Portfolio's
all-channel rows (Amazon + Flipkart + website), so a multiplier on top would count those sales twice.
Ideal FBA = daily x lead total; Ideal WH = daily x buffer. The `projection_row.stock_markup` column and
its migration stay (history); nothing reads them.
"""
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.projections import logic

pytestmark = pytest.mark.regression
REPO = Path(__file__).resolve().parent.parent
ROW = {"kg_30d": 300.0, "kg_7d": 70.0, "seasonal_impact": 1.0,
       "supplier_to_wh": 5, "packing": 2, "wh_to_ixd": 10, "ixd_to_fba": 5}


def test_markup_is_no_longer_an_edit_or_a_setting():
    assert "stock_markup" not in logic.EDITABLE
    assert "stock_markup" not in logic.EDIT_RANGES
    assert "stock_markup" not in logic.DEFAULT_SETTINGS
    assert logic.edit_error("stock_markup", 1.7) is not None


def test_a_stored_markup_is_ignored():
    settings = logic.settings_or_default({"stock_markup": 1.5})
    assert "stock_markup" not in settings
    plain = logic.compute(dict(ROW), settings)
    stored = logic.compute(dict(ROW, stock_markup=2.0), settings)
    assert plain == stored


def test_stock_to_hold_is_the_lead_time_and_buffer_with_no_multiplier():
    settings = logic.settings_or_default({})
    out = logic.compute(dict(ROW), settings)
    daily = max(70 / 7, 300 / 30) * (1 + settings["global_growth_rate"])
    assert out["ideal_fba"] == pytest.approx(daily * (22 + 7), abs=0.1)      # + 7 safety days
    assert out["ideal_wh"] == pytest.approx(daily * out["buffer_days"], abs=0.1)
    assert out["cover_days"] == pytest.approx(22 + out["buffer_days"] + 7, abs=0.1)


def test_migration_copies_current_markup_to_every_row(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config

    db_file = tmp_path / "m.db"
    url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    import app.config
    app.config.get_settings.cache_clear()
    try:
        cfg = Config(str(REPO / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO / "alembic"))
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "a1d5f0c3b7e2")
        eng = create_engine(url)
        with eng.begin() as conn:
            conn.execute(text("insert into portfolio_settings (name, value_json) values "
                              "('projection_blend', '{\"stock_markup\": 1.8}')"))
            for name in ("A", "B", "C"):
                conn.execute(text("insert into projection_row (parent_product) values (:n)"), {"n": name})
        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            got = [float(v) for (v,) in conn.execute(text("select stock_markup from projection_row"))]
        eng.dispose()
    finally:
        app.config.get_settings.cache_clear()
    assert got == [1.8, 1.8, 1.8]
