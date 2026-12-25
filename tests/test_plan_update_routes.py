"""Routes for the nightly plan: latest run, run now, force include (spec 7.3, 7.5)."""
from datetime import datetime

import pytest
from sqlalchemy import select

from app import ist
from app.models import PlanForceInclude, PlanUpdateRun, ShipmentPlanItem
from app.shipment import lock, plan_update, repository

pytestmark = pytest.mark.anyio
ASIN = "B0AAA00001"


@pytest.fixture
def office_hours(monkeypatch):
    monkeypatch.setattr(lock, "_now", lambda: datetime(2026, 12, 22, 11, 0, tzinfo=ist.IST))


async def test_latest_shows_the_newest_run_and_the_force_list(auth_client, ops_client, db):
    db.add(PlanUpdateRun(started_at=datetime(2026, 12, 21, 15, 0), finished_at=datetime(2026, 12, 21, 15, 1),
                         status="ok", total_before=800, total_after=760, rows_changed=12, source="nightly"))
    db.add(PlanForceInclude(asin=ASIN, created_by="admin"))
    await db.commit()
    for client in (auth_client, ops_client):
        r = await client.get("/shipment/plan-update/latest")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["run"]["status"] == "ok" and body["run"]["total_after"] == 760
        assert body["force_include"] == [ASIN]


async def test_latest_with_no_run_yet(auth_client):
    r = await auth_client.get("/shipment/plan-update/latest")
    assert r.status_code == 200 and r.json()["run"] is None


async def test_run_now_calls_the_job_as_manual(auth_client, monkeypatch):
    seen = {}

    async def fake(db, *, source, force=False, dry=False):
        seen.update(source=source, force=force, dry=dry)
        return {"status": "ok", "reason": None, "rows_changed": 3, "total_before": 1, "total_after": 2,
                "lines": [{"asin": ASIN}]}
    monkeypatch.setattr(plan_update, "run", fake)
    r = await auth_client.post("/shipment/plan-update/run", json={"force": True, "dry": False})
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert seen == {"source": "manual", "force": True, "dry": False}
    assert "lines" not in r.json()


async def test_run_now_is_admin_only_and_locked(ops_client, auth_client, office_hours):
    assert (await ops_client.post("/shipment/plan-update/run", json={})).status_code == 403
    assert (await auth_client.post("/shipment/plan-update/run", json={})).status_code == 423


async def test_force_include_add_and_remove(auth_client, read_committed):
    async def asins(s):
        return list((await s.execute(select(PlanForceInclude.asin))).scalars())
    r = await auth_client.post(f"/shipment/force-include/{ASIN}")
    assert r.status_code == 200, r.text
    assert (await auth_client.post(f"/shipment/force-include/{ASIN}")).status_code == 200   # repeat is fine
    assert await read_committed(asins) == [ASIN]
    assert (await auth_client.delete(f"/shipment/force-include/{ASIN}")).status_code == 200
    assert await read_committed(asins) == []


async def test_force_include_validates_and_locks(auth_client, ops_client, office_hours):
    assert (await ops_client.post(f"/shipment/force-include/{ASIN}")).status_code == 403
    assert (await auth_client.post(f"/shipment/force-include/{ASIN}")).status_code == 423


async def test_force_include_rejects_a_bad_asin(auth_client):
    assert (await auth_client.post("/shipment/force-include/nope")).status_code == 400


async def test_a_manual_to_ship_edit_is_recorded(auth_client, plan_factory, read_committed):
    plan = await plan_factory()
    r = await auth_client.post("/shipment/items", json={"items": [{"asin": ASIN, "shipment_plan": 77}]})
    assert r.status_code == 200, r.text
    items = {i.asin: i for i in await read_committed(repository.load_plan_items, plan.id)}
    assert items[ASIN].shipment_plan == 77 and items[ASIN].updated_by == "admin"
    assert items[ASIN].updated_at is not None


async def test_urgent_sorts_first_within_its_product(db, plan_factory, read_committed):
    plan = await plan_factory()
    rows = (await db.execute(select(ShipmentPlanItem).where(ShipmentPlanItem.plan_id == plan.id))).scalars()
    for item in rows:
        if item.asin == ASIN:            # Chana Sattu 1 kg, normally after the 0.5 kg
            item.urgent = True
    await db.commit()
    order = [i.asin for i in await read_committed(repository.load_plan_items, plan.id)]
    assert order.index(ASIN) < order.index("B0AAA00002")
    assert order[-1] == "B0CCC00001"     # Howrah still last: urgency never crosses products


async def test_the_active_plan_carries_the_nightly_figures(auth_client, plan_factory, db):
    plan = await plan_factory()
    rows = (await db.execute(select(ShipmentPlanItem).where(ShipmentPlanItem.plan_id == plan.id))).scalars()
    for item in rows:
        if item.asin == ASIN:
            item.target_units, item.have_units, item.plan_reason = 240, 197, "ok"
            item.urgent, item.cover_days, item.updated_by = True, 9.5, "nightly"
            item.updated_at = datetime(2026, 12, 21, 15, 0)
    await db.commit()
    body = (await auth_client.get("/shipment/active")).json()
    row = next(i for i in body["items"] if i["asin"] == ASIN)
    assert (row["target_units"], row["have_units"], row["plan_reason"]) == (240, 197, "ok")
    assert row["urgent"] is True and row["cover_days"] == 9.5
    assert row["updated_by"] == "nightly" and row["updated_at"].startswith("2026-12-21T15:00")
    other = next(i for i in body["items"] if i["asin"] == "B0AAA00002")
    assert other["target_units"] is None and other["urgent"] is False


def test_the_empty_screen_offers_the_plan_update():
    """With no active plan (first night, or a deleted plan) the job can create one, so the empty state
    must offer 'Run plan update now' too, not only the weekly CSV upload (owner, 22 Dec)."""
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "templates" / "shipment.html").read_text()
    empty = html[html.index('<div id="no-plan"'):html.index('<!-- Results -->')]
    assert 'id="no-plan-update"' in empty
    branch = html[html.index("if(!data.plan){"):html.index("adopt(data);", html.index("if(!data.plan){"))]
    assert "renderNoPlanUpdate()" in branch


@pytest.mark.parametrize("age_hours,reads", [(3, 1), (0.5, 0)])
async def test_run_now_rereads_stale_stock_once(auth_client, db, monkeypatch, age_hours, reads):
    """Pressing Run now with a morning stock reading must not just refuse: like the 20:30 job, it reads
    FBA stock once first when the reading is over 2 h old (owner hit five refusals, 22 Dec)."""
    from datetime import timedelta
    from app import scheduler as sched
    from app.inventory import refresh as inventory_refresh
    from app.models import FbaInventoryRefresh
    finished = datetime.utcnow() - timedelta(hours=age_hours)
    db.add(FbaInventoryRefresh(started_at=finished, finished_at=finished, status="done"))
    await db.commit()
    calls = {"read": 0}

    async def fake_read(source, **kw):
        calls["read"] += 1
        return {"status": "done"}

    async def fake_run(db, *, source, force=False, dry=False):
        return {"status": "ok", "reason": None, "rows_changed": 0, "total_before": 0, "total_after": 0, "lines": []}
    monkeypatch.setattr(inventory_refresh, "run", fake_read)
    monkeypatch.setattr(plan_update, "run", fake_run)
    monkeypatch.setattr(type(sched.get_settings()), "spapi_configured", property(lambda self: True))
    r = await auth_client.post("/shipment/plan-update/run", json={})
    assert r.status_code == 200 and calls["read"] == reads


def test_deleting_the_plan_shows_the_run_button_and_refreshes_history():
    """Owner, 26 Dec: after deleting the plan the empty card showed no "Run plan update now" and the
    history still listed the deleted plan as ACTIVE. The delete must re-render both."""
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "templates" / "shipment.html").read_text()
    start = html.index("async function clearPlan(){")
    body = html[start:html.index("\n}\n", start)]
    assert "renderNoPlanUpdate()" in body
    assert "loadHistory()" in body
