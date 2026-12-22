"""19:45 IST evening stock read, 20:30 IST plan update (spec 7.3)."""
from datetime import datetime, timedelta

import pytest

from app import ist
from app.models import FbaInventoryRefresh
from tests.test_retention_and_scheduler import _registered_jobs


def test_jobs_registered_at_ist_times(monkeypatch):
    from app import scheduler as sched
    jobs = _registered_jobs(monkeypatch, hour=6)
    assert sched.FBA_INVENTORY_EVENING_IST == (19, 45) and sched.PLAN_UPDATE_IST == (20, 30)
    assert ist.utc_hhmm(19, 45) == (14, 15) and ist.utc_hhmm(20, 30) == (15, 0)
    assert "hour='14'" in jobs["fba_inventory_refresh_evening"] and "minute='15'" in jobs["fba_inventory_refresh_evening"]
    assert "hour='15'" in jobs["plan_update"] and "minute='0'" in jobs["plan_update"]


@pytest.mark.anyio
@pytest.mark.parametrize("age,reads", [(timedelta(hours=3), 1), (timedelta(minutes=30), 0)])
async def test_plan_update_rereads_stale_stock_once(db, monkeypatch, age, reads):
    from app import scheduler as sched
    from app.inventory import refresh as inventory_refresh
    from app.shipment import plan_update

    finished = datetime.utcnow() - age
    db.add(FbaInventoryRefresh(started_at=finished, finished_at=finished, status="done"))
    await db.commit()
    calls = {"read": 0, "update": []}

    async def fake_read(source, **kw):
        calls["read"] += 1
        assert source == "plan_update"
        return {"status": "done"}

    async def fake_update(session, *, source, force=False, dry=False):
        calls["update"].append(source)
        return {"status": "ok"}
    monkeypatch.setattr(inventory_refresh, "run", fake_read)
    monkeypatch.setattr(plan_update, "run", fake_update)
    monkeypatch.setattr(type(sched.get_settings()), "spapi_configured", property(lambda self: True))
    await sched.scheduled_plan_update()
    assert calls["read"] == reads and calls["update"] == ["nightly"]


@pytest.mark.anyio
@pytest.mark.parametrize("live,dry", [(False, True), (True, False)])
async def test_the_nightly_run_stays_dry_until_switched_live(db, monkeypatch, live, dry):
    """Deployed but not yet approved: the 20:30 job computes and records a dry run only, so the owner
    reviews a real night's numbers before the plan is ever rewritten (PLAN_UPDATE_LIVE=true)."""
    from app import scheduler as sched
    from app.shipment import plan_update
    finished = datetime.utcnow() - timedelta(minutes=30)
    db.add(FbaInventoryRefresh(started_at=finished, finished_at=finished, status="done"))
    await db.commit()
    seen = {}

    async def fake_update(session, *, source, force=False, dry=False):
        seen["dry"] = dry
        return {"status": "ok"}
    monkeypatch.setattr(plan_update, "run", fake_update)
    monkeypatch.setattr(sched.get_settings(), "plan_update_live", live)
    await sched.scheduled_plan_update()
    assert seen["dry"] is dry
