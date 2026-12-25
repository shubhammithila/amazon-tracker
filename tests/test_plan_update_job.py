"""The nightly plan update job (spec 7.3): writes the active plan in place, or refuses and writes nothing."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import (
    FbaInventoryRefresh, FbaInventoryRow, PlanForceInclude, PlanUpdateRun, ShipmentPackingDay,
    ShipmentPackingEntry, ShipmentPlan, ShipmentPlanItem,
)
from app.shipment import plan_update, repository

pytestmark = pytest.mark.anyio

A1, A2, A3 = "B0AAA00001", "B0AAA00002", "B0DDD00001"
ITEMS = [
    {"asin": A1, "item": "Chana Sattu", "weight": 1.0, "brand": "MF", "fba_sku": "MF-CH-1KG", "shipment_plan": 500},
    {"asin": A2, "item": "Chana Sattu", "weight": 0.5, "brand": "MF", "fba_sku": "MF-CH-500G", "shipment_plan": 300},
]


def _products(ideal=300.0, sizes=None):
    sizes = sizes if sizes is not None else [
        {"asin": A1, "weight": 1.0, "units_30d": 240, "active": True, "name": "Chana Sattu", "brand": "Mithila Foods"},
        {"asin": A2, "weight": 0.5, "units_30d": 120, "active": True, "name": "Chana Sattu", "brand": "Mithila Foods"},
    ]
    return [{"parent_asin": "B0PARENT01", "product": "Chana Sattu", "ideal_fba": ideal, "lead_total": 22,
             "sizes": sizes}]


@pytest.fixture
def products(monkeypatch):
    box = {"value": _products()}

    async def fake(db):
        return box["value"], {}
    monkeypatch.setattr(plan_update, "_products", fake)
    return box


async def _stock(db, *, age=timedelta(minutes=30), status="done", rows=None):
    finished = datetime.utcnow() - age
    run = FbaInventoryRefresh(started_at=finished - timedelta(minutes=2), finished_at=finished,
                              status=status, source="nightly")
    db.add(run)
    await db.flush()
    for asin, sku, units in (rows if rows is not None else [(A1, "MF-CH-1KG", 0), (A2, "MF-CH-500G", 0)]):
        db.add(FbaInventoryRow(refresh_id=run.id, seller_sku=sku, asin=asin, fulfillable=units))
    await db.commit()
    return run


async def _items(read_committed, plan_id):
    async def q(s):
        return {i.asin: i for i in (await s.execute(select(ShipmentPlanItem)
                                                   .where(ShipmentPlanItem.plan_id == plan_id))).scalars()}
    return await read_committed(q)


async def _runs(read_committed):
    async def q(s):
        return list((await s.execute(select(PlanUpdateRun).order_by(PlanUpdateRun.id))).scalars())
    return await read_committed(q)


async def test_updates_active_plan_in_place(db, plan_factory, products, read_committed, count_rows):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db)
    day = ShipmentPackingDay(plan_id=plan.id, pack_date="2026-12-21", status="open", total_units=0)
    db.add(day)
    await db.commit()
    days_before = await count_rows(ShipmentPackingDay)
    entries_before = await count_rows(ShipmentPackingEntry)

    out = await plan_update.run(db, source="nightly")
    assert out["status"] == "ok", out
    items = await _items(read_committed, plan.id)
    assert (items[A1].shipment_plan, items[A2].shipment_plan) == (240, 120)
    assert items[A1].updated_by == "nightly" and items[A1].plan_reason == "ok"
    assert items[A1].target_units == 240 and items[A1].have_units == 0
    active = await read_committed(repository.get_active_plan)
    assert active.id == plan.id
    assert await count_rows(ShipmentPlan) == 1
    assert await count_rows(ShipmentPackingDay) == days_before
    assert await count_rows(ShipmentPackingEntry) == entries_before
    assert out["total_before"] == 800 and out["total_after"] == 360


async def test_inserts_new_eligible_size_and_zeroes_dropped_one(db, plan_factory, products, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db, rows=[(A1, "MF-CH-1KG", 0), (A2, "MF-CH-500G", 0), (A3, "MF-CH-2KG", 0)])
    products["value"] = _products(sizes=[
        {"asin": A1, "weight": 1.0, "units_30d": 240, "active": True, "name": "Chana Sattu", "brand": "Mithila Foods"},
        {"asin": A2, "weight": 0.5, "units_30d": 5, "active": True, "name": "Chana Sattu", "brand": "Mithila Foods"},
        {"asin": A3, "weight": 2.0, "units_30d": 30, "active": True, "name": "Chana Sattu", "brand": "Mithila Foods"},
    ])
    assert (await plan_update.run(db, source="nightly"))["status"] == "ok"
    items = await _items(read_committed, plan.id)
    assert items[A2].shipment_plan == 0 and items[A2].plan_reason == "below_10_units"
    assert items[A2].excluded_at is None
    assert items[A3].fba_sku == "MF-CH-2KG" and items[A3].shipment_plan > 0
    assert items[A3].brand == "MF" and items[A3].sort_product == "chana sattu"


async def test_a_plan_row_missing_from_projections_goes_to_zero(db, plan_factory, products, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS] + [
        {"asin": "B0ZZZ00001", "item": "Old Thing", "weight": 1.0, "brand": "MF", "fba_sku": "X", "shipment_plan": 70}])
    await _stock(db)
    await plan_update.run(db, source="nightly")
    items = await _items(read_committed, plan.id)
    assert items["B0ZZZ00001"].shipment_plan == 0 and items["B0ZZZ00001"].plan_reason == "no_projection"


async def test_creates_active_plan_only_when_none(db, products, read_committed, count_rows):
    await _stock(db)
    out = await plan_update.run(db, source="nightly")
    assert out["status"] == "ok" and out["created_plan"] is True
    plan = await read_committed(repository.get_active_plan)
    assert plan is not None
    out = await plan_update.run(db, source="nightly")
    assert out["created_plan"] is False
    assert await count_rows(ShipmentPlan) == 1
    items = await _items(read_committed, plan.id)
    assert items[A1].shipment_plan == 240


async def test_refuses_without_fresh_stock(db, plan_factory, products, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db, age=timedelta(hours=3))
    out = await plan_update.run(db, source="nightly")
    assert out["status"] == "refused" and "2 h" in out["reason"]
    items = await _items(read_committed, plan.id)
    assert (items[A1].shipment_plan, items[A2].shipment_plan) == (500, 300)
    assert [r.status for r in await _runs(read_committed)] == ["refused"]


async def test_refuses_refused_stock_run(db, plan_factory, products, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db)
    await _stock(db, age=timedelta(minutes=5), status="refused", rows=[])
    out = await plan_update.run(db, source="nightly")
    assert out["status"] == "refused" and "refused" in out["reason"]
    assert (await _items(read_committed, plan.id))[A1].shipment_plan == 500


async def test_refuses_when_projections_is_empty(db, plan_factory, products, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db)
    products["value"] = []
    out = await plan_update.run(db, source="nightly")
    assert out["status"] == "refused" and "Projections" in out["reason"]
    assert (await _items(read_committed, plan.id))[A1].shipment_plan == 500


async def test_refuses_over_50_percent_change_unless_forced(db, plan_factory, products, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db)
    db.add(PlanUpdateRun(started_at=datetime.utcnow(), status="ok", total_after=1000, dry=False))
    await db.commit()
    products["value"] = _products(ideal=1600 / 1.2)    # 1kg 0.8 x ideal + 500g 0.4 x ideal = 1,600 units
    out = await plan_update.run(db, source="nightly")
    assert out["status"] == "refused" and out["total_after"] == 1600, out
    assert (await _items(read_committed, plan.id))[A1].shipment_plan == 500
    out = await plan_update.run(db, source="manual", force=True)
    assert out["status"] == "ok"
    items = await _items(read_committed, plan.id)
    assert items[A1].shipment_plan + items[A2].shipment_plan == 1600
    assert items[A1].updated_by == "manual"


async def test_second_run_compares_to_last_writing_run(db, plan_factory, products, read_committed):
    await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db)
    db.add_all([
        PlanUpdateRun(started_at=datetime.utcnow(), status="ok", total_after=360, dry=False),
        PlanUpdateRun(started_at=datetime.utcnow(), status="refused", total_after=5000, dry=False),
        PlanUpdateRun(started_at=datetime.utcnow(), status="ok", total_after=9000, dry=True),
    ])
    await db.commit()
    out = await plan_update.run(db, source="nightly")
    assert out["status"] == "ok", out          # 360 vs 360: the refused and dry runs are not the baseline
    out = await plan_update.run(db, source="manual")
    assert out["status"] == "ok", out          # the same night, again: compares with the run just written


async def test_dry_run_writes_only_the_run_record(db, plan_factory, products, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db)
    out = await plan_update.run(db, source="manual", dry=True)
    assert out["status"] == "ok" and out["total_after"] == 360
    assert {l["asin"]: l["to_ship"] for l in out["lines"]} == {A1: 240, A2: 120}
    items = await _items(read_committed, plan.id)
    assert (items[A1].shipment_plan, items[A2].shipment_plan) == (500, 300)
    assert items[A1].updated_by is None
    assert [(r.status, r.dry) for r in await _runs(read_committed)] == [("ok", True)]


async def test_force_include_persists_across_runs(db, plan_factory, products, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db)
    db.add(PlanForceInclude(asin=A2, created_by="admin"))
    await db.commit()
    products["value"] = _products(sizes=[
        {"asin": A1, "weight": 1.0, "units_30d": 240, "active": True},
        {"asin": A2, "weight": 0.5, "units_30d": 2, "active": True},
    ])
    for _ in range(2):
        assert (await plan_update.run(db, source="nightly"))["status"] == "ok"
        items = await _items(read_committed, plan.id)
        assert items[A2].plan_reason == "force_included" and items[A2].shipment_plan > 0


async def test_packed_unshipped_boxes_are_subtracted(db, plan_factory, products, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    await _stock(db, rows=[(A1, "MF-CH-1KG", 100), (A2, "MF-CH-500G", 0)])
    day = ShipmentPackingDay(plan_id=plan.id, pack_date="2026-12-22", status="submitted", total_units=97)
    db.add(day)
    await db.flush()
    db.add(ShipmentPackingEntry(day_id=day.id, asin=A1, units=97))
    await db.commit()
    await plan_update.run(db, source="nightly")
    items = await _items(read_committed, plan.id)
    assert items[A1].have_units == 197 and items[A1].shipment_plan == 40


async def test_an_error_records_failed_and_writes_no_rows(db, plan_factory, monkeypatch, read_committed):
    plan_id = (await plan_factory(items=[dict(i) for i in ITEMS])).id   # the rollback expires `plan`
    await _stock(db)

    async def fake(db):
        return _products(), {}
    monkeypatch.setattr(plan_update, "_products", fake)

    def boom(*a, **k):
        raise ValueError("bad numbers")
    monkeypatch.setattr(plan_update.daily_plan, "compute", boom)
    out = await plan_update.run(db, source="nightly")
    assert out["status"] == "failed" and "bad numbers" in out["reason"]
    assert (await _items(read_committed, plan_id))[A1].shipment_plan == 500
    assert [r.status for r in await _runs(read_committed)] == ["failed"]


async def test_confirming_a_shipment_stamps_its_days_once(db, plan_factory, read_committed):
    plan = await plan_factory(items=[dict(i) for i in ITEMS])
    db.add(ShipmentPackingDay(plan_id=plan.id, pack_date="2026-12-22", status="verified"))
    await db.commit()
    ids = dict(inbound_plan_id="wf1", amazon_shipment_id="sh1", confirmation_id="FBA1",
               warehouse_id="BOM7", state="Maharashtra")
    await repository.attach_amazon_shipment(db, plan.id, ["2026-12-22"], **ids)
    first = (await read_committed(repository.get_day, plan.id, "2026-12-22")).shipment_confirmed_at
    assert first is not None and datetime.utcnow() - first < timedelta(minutes=1)
    await repository.attach_amazon_shipment(db, plan.id, ["2026-12-22"], **ids)
    assert (await read_committed(repository.get_day, plan.id, "2026-12-22")).shipment_confirmed_at == first


async def test_products_come_from_projections_with_inactive_rows(db, monkeypatch):
    from app.projections import service
    from app.shipment import catalogue
    seen = {}

    async def build(db, *, include_inactive=False, today=None):
        seen["include_inactive"] = include_inactive
        return {"rows": [{"key": "B0PARENT01", "product": "Chana Sattu", "ideal_fba": 12.5, "lead_total": 22,
                          "sizes": [{"asin": A1, "weight": 1.0, "units_30d": 40, "active": True}]}]}

    async def sheet(*, fresh=False):
        return {A1: {"fba_sku": "MF-CH-1KG"}}, None, "sheet"
    monkeypatch.setattr(service, "build", build)
    monkeypatch.setattr(catalogue, "load_catalogue", sheet)
    products, got_sheet = await plan_update._products(db)
    assert seen["include_inactive"] is True       # inactive sizes must reach compute() to be zeroed
    assert products == [{"parent_asin": "B0PARENT01", "product": "Chana Sattu", "ideal_fba": 12.5,
                         "lead_total": 22, "sizes": [{"asin": A1, "weight": 1.0, "units_30d": 40, "active": True}]}]
    assert got_sheet[A1]["fba_sku"] == "MF-CH-1KG"


async def test_the_sales_projection_stock_and_deficit_columns_are_filled(db, plan_factory, products,
                                                                         read_committed):
    """Owner, 26 Dec: "sales and projection fba stock is not displaying". Every nightly run fills the
    old weekly columns: Sales = 30-day units, Proj = target units, FBA Stock = units in the stock
    reading, Deficit = target - have. Rows it inserts and rows it updates alike."""
    plan = await plan_factory(items=[dict(ITEMS[0])])                      # A1 exists, A2 is new
    await _stock(db, rows=[(A1, "MF-CH-1KG", 40), (A2, "MF-CH-500G", 100)])
    assert (await plan_update.run(db, source="nightly"))["status"] == "ok"
    items = await _items(read_committed, plan.id)
    for asin, units_30d, held in ((A1, 240, 40), (A2, 120, 100)):
        i = items[asin]
        assert i.sales_7d == units_30d, asin
        assert i.projection == i.target_units, asin
        assert i.fba_stock == held, asin
        assert i.deficit == i.target_units - i.have_units, asin
