"""scripts/plan_update_status.py: what the morning brief says about the nightly FBA plan."""
import importlib.util
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("plan_update_status", REPO / "scripts" / "plan_update_status.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def dbfile(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    import app.config
    f = tmp_path / "tracker.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{f.as_posix()}")
    app.config.get_settings.cache_clear()
    try:
        cfg = Config(str(REPO / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO / "alembic"))
        cfg.set_main_option("sqlalchemy.url", f"sqlite:///{f.as_posix()}")
        command.upgrade(cfg, "head")
    finally:
        app.config.get_settings.cache_clear()
    return f


def test_status_json_shape(dbfile):
    now = datetime(2026, 12, 22, 3, 0)
    con = sqlite3.connect(dbfile)
    con.execute("insert into plan_update_run (started_at, finished_at, status, reason, rows_changed, total_before, "
                "total_after, dry, source, forced) values (?, ?, 'refused', 'stock too old', 0, 800, 1600, 0, 'nightly', 0)",
                (now - timedelta(hours=6), now - timedelta(hours=6)))
    con.execute("insert into shipment_plans (id, status, label) values (1, 'active', 'Daily')")
    rows = [("B0URGENT01", "Chana Sattu", 1.0, 80, 240, 100, "ok", 1, 9.5),
            ("B0URGENT02", "Jau Sattu", 1.0, 10, 60, 50, "ok", 1, 20.0),
            ("B0SMALL001", "Flax", 0.5, 0, 0, 3, "below_10_units", 0, None),
            ("B0NOSKU001", "Rice", 5.0, 0, 0, 0, "no_fba_sku", 0, None),
            ("B0FINE0001", "Ragi", 1.0, 20, 40, 30, "ok", 0, 40.0)]
    for asin, item, w, ship, target, have, reason, urgent, cover in rows:
        con.execute("insert into shipment_plan_items (plan_id, asin, item, weight, brand_rank, shipment_plan, "
                    "target_units, have_units, plan_reason, urgent, cover_days) values (1,?,?,?,0,?,?,?,?,?,?)",
                    (asin, item, w, ship, target, have, reason, urgent, cover))
    con.execute("insert into plan_lock_override (started_at, ends_at, reason, started_by) values (?,?,?,?)",
                (now - timedelta(hours=10), now - timedelta(hours=9, minutes=30), "truck early", "shubham"))
    con.execute("insert into plan_lock_override (started_at, ends_at, reason, started_by) values (?,?,?,?)",
                (now - timedelta(days=3), now - timedelta(days=3), "old", "shubham"))
    for day, parent in (("2026-12-01", "B0PARENTAA"), ("2026-12-20", "B0PARENTBB")):
        con.execute("insert into economics_daily (day, child_asin, seller_sku, parent_asin) values (?, 'B0MOVED001', 'S', ?)",
                    (day, parent))
        con.execute("insert into economics_daily (day, child_asin, seller_sku, parent_asin) values (?, 'B0MERGED01', 'S', ?)",
                    (day, parent))
    con.execute("insert into family_merge (child_asin, family_parent_asin, created_at) values ('B0MERGED01', 'B0PARENTAA', ?)", (now,))
    con.commit(); con.close()

    out = _load().status(str(dbfile), now=now)
    assert set(out) == {"run", "errors", "urgent", "left_out", "unlocks", "parent_changes"}
    assert out["run"]["status"] == "refused"
    assert any("stock too old" in e for e in out["errors"])
    assert [u["asin"] for u in out["urgent"]] == ["B0URGENT01", "B0URGENT02"]     # biggest gap first
    assert {(l["asin"], l["reason"]) for l in out["left_out"]} == {("B0SMALL001", "below_10_units"), ("B0NOSKU001", "no_fba_sku")}
    assert [u["reason"] for u in out["unlocks"]] == ["truck early"]
    assert [p["asin"] for p in out["parent_changes"]] == ["B0MOVED001"]
    assert out["parent_changes"][0]["to"] == "B0PARENTBB"


def test_no_run_is_an_error(dbfile):
    out = _load().status(str(dbfile), now=datetime(2026, 12, 22, 3, 0))
    assert out["run"] is None and out["errors"]


def test_a_run_older_than_a_day_is_an_error(dbfile):
    now = datetime(2026, 12, 22, 3, 0)
    con = sqlite3.connect(dbfile)
    con.execute("insert into plan_update_run (started_at, finished_at, status, rows_changed, dry, source, forced) "
                "values (?, ?, 'ok', 3, 0, 'nightly', 0)", (now - timedelta(hours=40), now - timedelta(hours=40)))
    con.commit(); con.close()
    out = _load().status(str(dbfile), now=now)
    assert any("did not run" in e for e in out["errors"])
