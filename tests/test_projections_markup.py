"""Markup is set per product on Projections (21 Dec 2026).

Asked for as *"the markup will be product wise. not overall since growth is already there overall."*
Growth stays account-wide; the account-wide markup becomes each product's starting value.
"""
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.projections import logic

pytestmark = pytest.mark.regression
REPO = Path(__file__).resolve().parent.parent
ROW = {"kg_30d": 300.0, "kg_7d": 70.0, "seasonal_impact": 1.0,
       "supplier_to_wh": 5, "packing": 2, "wh_to_ixd": 10, "ixd_to_fba": 5}


def test_markup_is_a_per_product_edit():
    assert "stock_markup" in logic.EDITABLE
    assert logic.edit_error("stock_markup", 1.7) is None


def test_row_markup_overrides_setting():
    settings = logic.settings_or_default({"stock_markup": 1.5})
    one = logic.compute(dict(ROW, stock_markup=1.0), settings)["ideal_fba"]
    two = logic.compute(dict(ROW, stock_markup=2.0), settings)["ideal_fba"]
    assert two == pytest.approx(one * 2, rel=1e-3)


def test_missing_row_markup_uses_setting():
    settings = logic.settings_or_default({"stock_markup": 1.5})
    a = logic.compute(dict(ROW), settings)["ideal_fba"]
    b = logic.compute(dict(ROW, stock_markup=1.5), settings)["ideal_fba"]
    assert a == b


@pytest.mark.parametrize("value", [0.9, 5.1, "x"])
def test_markup_out_of_range_rejected(value):
    assert logic.edit_error("stock_markup", value) is not None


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
