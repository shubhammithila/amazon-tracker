"""Category order Sattu, Chana, Flours, Staples, Misc, Seeds, then Howrah (owner, 21 Dec 2026).

Asked for as *"current sorting. sattu, chana, flours, staples, misc, seeds, howrah ye sahi hai"*.
Today's "Rice" bucket is renamed Staples and "Rest" Misc, and Misc now comes before Seeds. The owner's
stored category choices are kept: a product he put in Seeds (5 before) is still Seeds (6 now).
"""
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.shipment import logic

pytestmark = pytest.mark.regression
REPO = Path(__file__).resolve().parent.parent


def test_labels_and_order():
    assert logic.CATEGORY_LABELS == {1: "Sattu", 2: "Chana", 3: "Flours", 4: "Staples", 5: "Misc", 6: "Seeds"}


def test_unmatched_is_misc():
    assert logic.category_for("Makhana") == 5
    assert logic.DEFAULT_CATEGORY == 5


def test_seed_is_last_category():
    assert logic.category_for("Flax Seeds") == 6
    assert logic.category_for("Katarni Chuda") == 4


def test_migration_swaps_stored_5_and_6(tmp_path, monkeypatch):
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
        command.upgrade(cfg, "b2e6a1d4c8f3")
        eng = create_engine(url)
        with eng.begin() as conn:
            for key, prio, src in (("flax", 5, "keyword"), ("posta", 5, "manual"),
                                   ("makhana", 6, "keyword"), ("ghee", 6, "manual"), ("sattu", 1, "keyword")):
                conn.execute(text("insert into product_categories (product_key, priority, source) "
                                  "values (:k, :p, :s)"), {"k": key, "p": prio, "s": src})
        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            got = dict(conn.execute(text("select product_key, priority from product_categories")).all())
        eng.dispose()
    finally:
        app.config.get_settings.cache_clear()
    assert got == {"flax": 6, "posta": 6, "makhana": 5, "ghee": 5, "sattu": 1}
