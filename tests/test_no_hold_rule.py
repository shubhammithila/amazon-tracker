"""The carton/unit hold rule is removed (owner, 21 Dec 2026: "remove the hold rule").

With a daily plan, small days are normal. A submitted day goes straight to `submitted`; days already
held are released to `submitted` by the migration, keeping their old hold reason for the record.
"""
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.shipment import logic, repository

pytestmark = pytest.mark.regression
REPO = Path(__file__).resolve().parent.parent


@pytest.mark.anyio
async def test_small_day_submits_without_hold(ops_client, plan_factory, read_committed):
    plan = await plan_factory()
    await ops_client.post("/shipment/packing/2026-07-30",
                          json={"entries": [{"asin": "B0AAA00001", "units": 40}], "cartons": 3})
    r = await ops_client.post("/shipment/packing/2026-07-30/submit")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == logic.STATUS_SUBMITTED and r.json()["held"] is False
    day = await read_committed(repository.get_day, plan.id, "2026-07-30")
    assert day.status == logic.STATUS_SUBMITTED and day.hold_reason is None


@pytest.mark.anyio
async def test_thresholds_route_gone(auth_client, plan_factory):
    plan = await plan_factory()
    r = await auth_client.patch(f"/shipment/plan/{plan.id}/thresholds", json={"min_cartons": 1, "min_units": 1})
    assert r.status_code in (404, 405)


def test_migration_releases_held_days(tmp_path, monkeypatch):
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
        command.upgrade(cfg, "d4a8c3f6e0b5")
        eng = create_engine(url)
        with eng.begin() as conn:
            conn.execute(text("insert into shipment_plans (id, status) values (1, 'active')"))
            conn.execute(text("insert into shipment_packing_days (plan_id, pack_date, status, hold_reason) values "
                              "(1, '2026-12-20', 'held', '3 cartons / 40 units'), (1, '2026-12-21', 'open', null)"))
        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            got = conn.execute(text("select pack_date, status, hold_reason from shipment_packing_days order by pack_date")).all()
        eng.dispose()
    finally:
        app.config.get_settings.cache_clear()
    assert [tuple(r) for r in got] == [("2026-12-20", "submitted", "3 cartons / 40 units"), ("2026-12-21", "open", None)]
