"""The nightly FBA plan update (spec 2026-12-21, section 7.3).

Read -> compute -> compare -> write, in one transaction. It rewrites To Ship on the ACTIVE plan in
place. It never closes, finalises or deletes a plan, and never touches packing days or entries. A
row that stops being eligible goes to To Ship 0 with a reason; it is never excluded or deleted, so
packed boxes always keep a plan row (the GST-line rule).

It writes NOTHING (status `refused`, the reason recorded) when:
- there is no `done` FBA stock reading under STOCK_MAX_AGE old, or the newest reading was refused;
- Projections has no rows (its 30 days are not all stored) or fails to build;
- the new total differs from the last written run's by more than MAX_CHANGE, unless forced.
Any other error records `failed` with the message and writes no plan rows.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import select

from app.models import (
    PlanForceInclude, PlanUpdateRun, ShipmentPackingDay, ShipmentPlanItem,
)
from app.shipment import daily_plan, logic, repository

logger = logging.getLogger(__name__)

STOCK_MAX_AGE = timedelta(hours=2)
MAX_CHANGE = 0.5            # +/-50% against the last written run (owner-approved anti-goal 1)
NOT_IN_PROJECTIONS = "no_projection"
STATE = {"running": False}


def _now() -> datetime:
    """UTC, naive, like every stored timestamp. A seam for tests."""
    return datetime.utcnow()


async def _products(db) -> tuple[list[dict], dict]:
    """(Projections rows as compute() input, the MRP-sheet catalogue {asin: {...}})."""
    from app.projections import service as proj_service
    from app.shipment import catalogue

    data = await proj_service.build(db, include_inactive=True)
    products = [{"parent_asin": r["key"], "product": r.get("product") or "",
                 "ideal_fba": r.get("ideal_fba"), "lead_total": r.get("lead_total"),
                 "sizes": r.get("sizes") or []} for r in data.get("rows") or []]
    sheet, _, _ = await catalogue.load_catalogue()
    return products, sheet or {}


async def _baseline(db) -> int | None:
    """total_after of the last run that wrote: status ok and not dry. Never a refused or dry run."""
    return (await db.execute(
        select(PlanUpdateRun.total_after)
        .where(PlanUpdateRun.status == "ok", PlanUpdateRun.dry.is_(False))
        .order_by(PlanUpdateRun.id.desc()).limit(1)
    )).scalar()


async def refresh_stock_if_stale(db, source: str) -> dict | None:
    """Read FBA stock once when the latest good reading is over STOCK_MAX_AGE old (or missing), so a run
    does not refuse just because the 19:45 read failed or the owner pressed Run now in the afternoon.
    Read-only at Amazon. Returns the read's result, or None when the reading was fresh enough."""
    from app.config import get_settings
    from app.inventory import refresh as inventory_refresh, repository as inv_repo

    good = await inv_repo.latest_good(db)
    if good is not None and good.finished_at is not None and _now() - good.finished_at <= STOCK_MAX_AGE:
        return None
    if not get_settings().spapi_configured:
        return None
    result = await inventory_refresh.run(source)
    await db.commit()          # end this session's read snapshot so the new reading is visible
    return result


async def latest_run(db) -> PlanUpdateRun | None:
    return (await db.execute(select(PlanUpdateRun).order_by(PlanUpdateRun.id.desc()).limit(1))).scalar()


def _stock_refusal(good, newest, now: datetime) -> str | None:
    if newest is not None and newest.status == "refused" and (good is None or newest.id > good.id):
        return ("The newest FBA stock reading was refused (Amazon listed every SKU at zero), so the "
                "plan was not updated. Yesterday's quantities stand.")
    if good is None or good.finished_at is None or now - good.finished_at > STOCK_MAX_AGE:
        hours = int(STOCK_MAX_AGE.total_seconds() // 3600)
        return (f"No FBA stock reading from the last {hours} h, so the plan was not updated. "
                "Yesterday's quantities stand.")
    return None


def _fba_skus(stock_rows: list[dict], sheet: dict, items: dict[str, ShipmentPlanItem]) -> dict[str, str]:
    """FBA SKU per ASIN: Amazon's inventory list first (the SKU holding most units), then the MRP
    sheet's FBA SKU column, then the SKU already on the plan row."""
    best: dict[str, tuple[int, str]] = {}
    for r in stock_rows:
        asin, sku = r.get("asin"), r.get("seller_sku")
        if not asin or not sku:
            continue
        held = int(r.get("held") or 0)
        if asin not in best or held > best[asin][0]:
            best[asin] = (held, sku)
    out = {asin: sku for asin, (_, sku) in best.items()}
    for asin, entry in sheet.items():
        if not out.get(asin) and (entry or {}).get("fba_sku"):
            out[asin] = entry["fba_sku"]
    for asin, item in items.items():
        if not out.get(asin) and item.fba_sku:
            out[asin] = item.fba_sku
    return out


def _line_dict(line: daily_plan.Line) -> dict:
    return {"asin": line.asin, "parent_asin": line.parent_asin, "target_units": line.target_units,
            "have_units": line.have_units, "share": round(line.share, 4), "to_ship": line.to_ship,
            "reason": line.reason, "urgent": line.urgent, "cover_days": line.cover_days}


async def _record(db, *, status, reason, source, dry, forced, started, stock_id=None,
                  rows_changed=0, total_before=None, total_after=None) -> PlanUpdateRun:
    row = PlanUpdateRun(started_at=started, finished_at=_now(), status=status, reason=reason,
                        stock_refresh_id=stock_id, rows_changed=rows_changed,
                        total_before=total_before, total_after=total_after, dry=dry,
                        source=source, forced=forced)
    db.add(row)
    await db.commit()
    return row


async def run(db, *, source: str, force: bool = False, dry: bool = False) -> dict:
    """One plan update. `source` is "nightly" or "manual"; it is also what `updated_by` records."""
    if STATE["running"]:
        return {"status": "refused", "reason": "A plan update is already running.", "rows_changed": 0,
                "total_before": None, "total_after": None, "lines": []}
    STATE["running"] = True
    started = _now()
    try:
        return await _run(db, source=source, force=force, dry=dry, started=started)
    except Exception as exc:  # noqa: BLE001 - recorded on the run, shown on screen and in the brief
        logger.exception("plan update failed")
        await db.rollback()
        message = (str(exc) or exc.__class__.__name__)[:500]
        await _record(db, status="failed", reason=message, source=source, dry=dry, forced=force,
                      started=started)
        return {"status": "failed", "reason": message, "rows_changed": 0, "total_before": None,
                "total_after": None, "lines": []}
    finally:
        STATE["running"] = False


async def _run(db, *, source, force, dry, started) -> dict:
    from app.inventory import logic as inv_logic, repository as inv_repo

    def refused(reason, **extra):
        return {"status": "refused", "reason": reason, "rows_changed": 0, "total_before": None,
                "total_after": None, "lines": [], **extra}

    good = await inv_repo.latest_good(db)
    newest = await inv_repo.latest(db)
    why = _stock_refusal(good, newest, _now())
    if why:
        await _record(db, status="refused", reason=why, source=source, dry=dry, forced=force,
                      started=started, stock_id=newest.id if newest else None)
        return refused(why)

    try:
        products, sheet = await _products(db)
    except Exception as exc:  # noqa: BLE001
        why = f"Projections could not be built ({exc}), so the plan was not updated."
        await _record(db, status="refused", reason=why[:500], source=source, dry=dry, forced=force,
                      started=started, stock_id=good.id)
        return refused(why)
    if not products:
        why = ("Projections has no rows (its last 30 days are not all stored), so the plan was not "
               "updated. Yesterday's quantities stand.")
        await _record(db, status="refused", reason=why, source=source, dry=dry, forced=force,
                      started=started, stock_id=good.id)
        return refused(why)

    plan = await repository.get_active_plan(db)
    items: dict[str, ShipmentPlanItem] = {}
    days: list = []
    if plan is not None:
        for item in (await db.execute(select(ShipmentPlanItem)
                                      .where(ShipmentPlanItem.plan_id == plan.id))).scalars():
            items.setdefault(item.asin, item)
        days = list((await db.execute(select(ShipmentPackingDay)
                                      .where(ShipmentPackingDay.plan_id == plan.id))).scalars())

    stock_rows = await inv_repo.rows_for(db, good.id)
    fba_held = inv_logic.units_by_asin(stock_rows)
    have = daily_plan.have_units(fba_held, days, good.started_at)
    force_set = set((await db.execute(select(PlanForceInclude.asin))).scalars())
    skus = _fba_skus(stock_rows, sheet, items)
    lines = daily_plan.compute(products, have, skus, force_set)

    by_asin: dict[str, daily_plan.Line] = {}
    for line in lines:
        by_asin.setdefault(line.asin, line)
    total_before = sum(int(i.shipment_plan or 0) for i in items.values() if i.excluded_at is None)
    total_after = sum(l.to_ship for l in by_asin.values()
                      if not (l.asin in items and items[l.asin].excluded_at is not None))

    baseline = await _baseline(db)
    if not force and baseline and abs(total_after - baseline) / baseline > MAX_CHANGE:
        why = (f"The new plan total ({total_after:,} units) differs from the last one "
               f"({baseline:,}) by more than {int(MAX_CHANGE * 100)}%, so it was not applied. "
               "Yesterday's quantities stand; apply it with 'Run plan update now' and Force.")
        await _record(db, status="refused", reason=why, source=source, dry=dry, forced=force,
                      started=started, stock_id=good.id, total_before=total_before,
                      total_after=total_after)
        return refused(why, total_before=total_before, total_after=total_after,
                       lines=[_line_dict(l) for l in by_asin.values()])

    changed = 0
    created_plan = False
    if not dry:
        if plan is None:
            plan = await repository.create_plan(db, [], label=f"Daily plan {_now():%Y-%m-%d}",
                                                status=repository.STATUS_ACTIVE)
            created_plan = True
        changed = await _write(db, plan.id, items, by_asin, sheet, products, source, skus, fba_held)

    await _record(db, status="ok", reason="Created the active plan." if created_plan else None,
                  source=source, dry=dry, forced=force, started=started, stock_id=good.id,
                  rows_changed=changed, total_before=total_before, total_after=total_after)
    return {"status": "ok", "reason": None, "rows_changed": changed, "total_before": total_before,
            "total_after": total_after, "created_plan": created_plan,
            "lines": [_line_dict(l) for l in by_asin.values()]}


def _columns(asin: str, line, units_30d: dict[str, int], fba_held: dict[str, int]) -> dict:
    """The weekly plan's columns, filled from the nightly figures (owner, 26 Dec: "sales and
    projection fba stock is not displaying"): Sales = 30-day units, Proj = target units, FBA Stock =
    units in the stock reading, Deficit = target - have."""
    target = line.target_units if line else 0
    have = line.have_units if line else 0
    return {"sales_7d": int(units_30d.get(asin, 0)), "projection": int(target),
            "fba_stock": int(fba_held.get(asin, 0)), "deficit": int(target - (have or 0))}


async def _write(db, plan_id, items, by_asin, sheet, products, source, skus, fba_held=None) -> int:
    now = _now()
    fba_held = fba_held or {}
    names = {s["asin"]: (s.get("name") or p["product"], s.get("brand") or "")
             for p in products for s in p["sizes"]}
    units_30d = {s["asin"]: int(s.get("units_30d") or 0) for p in products for s in p["sizes"]}
    changed = 0
    seen_products: dict[str, str] = {}
    for asin, item in items.items():
        line = by_asin.get(asin)
        to_ship = line.to_ship if line else 0
        if int(item.shipment_plan or 0) != to_ship:
            changed += 1
        item.shipment_plan = to_ship
        item.target_units = line.target_units if line else 0
        item.have_units = line.have_units if line else None
        item.share = round(line.share, 4) if line else 0
        item.plan_reason = line.reason if line else NOT_IN_PROJECTIONS
        item.urgent = bool(line and line.urgent)
        item.cover_days = line.cover_days if line else None
        for column, value in _columns(asin, line, units_30d, fba_held).items():
            setattr(item, column, value)
        item.updated_at = now
        item.updated_by = source
        if line and not item.fba_sku and skus.get(asin):
            item.fba_sku = skus[asin]
    for asin, line in by_asin.items():
        if asin in items or line.reason not in (daily_plan.OK, daily_plan.FORCE_INCLUDED):
            continue
        entry = sheet.get(asin) or {}
        name, brand_name = names.get(asin, ("", ""))
        product = entry.get("name") or name
        brand_name = entry.get("brand") or brand_name
        key = product.casefold()[:120]
        if key:
            seen_products.setdefault(key, product)
        brand = "MF" if "mithila" in brand_name.lower() else "HF"
        weight = next((s.get("weight") for p in products for s in p["sizes"] if s["asin"] == asin), 0)
        db.add(ShipmentPlanItem(
            plan_id=plan_id, asin=asin, fba_sku=skus.get(asin) or "", brand=brand,
            item=product, sort_product=key, brand_rank=logic.brand_rank_for(brand),
            weight=weight or 0, **_columns(asin, line, units_30d, fba_held),
            shipment_plan=line.to_ship, available=0, s=False, m=False, b=False,
            target_units=line.target_units, have_units=line.have_units,
            share=round(line.share, 4), plan_reason=line.reason, urgent=line.urgent,
            cover_days=line.cover_days, updated_at=now, updated_by=source,
        ))
        changed += 1
    await db.flush()
    if seen_products:
        await repository.ensure_categories(db, seen_products)
    return changed

