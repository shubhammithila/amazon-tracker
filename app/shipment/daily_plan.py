"""The nightly FBA packing plan's arithmetic (spec 2026-12-21, sections 7.3 and 7.4).

Pure functions: no database, no clock. `plan_update.run` feeds them and writes the result.

Per Projections product row:
1. target kg = the row's Ideal FBA;
2. eligible sizes: active, known weight, an FBA SKU, and >= 10 units in 30 days (or force-included);
3. share = the size's 30-day kg / the eligible sizes' 30-day kg (a forced size counts at least
   FORCE_FLOOR_UNITS units of its weight);
4. target units = target kg x share / weight;
5. have = FBA held units + packed units not yet in that reading (see `have_units`);
6. to ship = round_to_10(max(0, target - have)).
Sizes that are not eligible stay in the result with To Ship 0 and a reason, never dropped.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from app.shipment import logic

MIN_UNITS_30D = 10          # owner's rule 3: fewer than 10 units in 30 days -> left out
FORCE_FLOOR_UNITS = 10      # a force-included size with little or no sales counts as this many

OK = "ok"
FORCE_INCLUDED = "force_included"
BELOW_10 = "below_10_units"
INACTIVE = "inactive"
NO_WEIGHT = "no_weight"
NO_FBA_SKU = "no_fba_sku"
NO_PROJECTION = "no_projection"


@dataclass
class Line:
    asin: str
    parent_asin: str
    target_units: int
    have_units: int
    share: float
    to_ship: int
    reason: str
    urgent: bool
    cover_days: float | None


def _num(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _cover(have: int, units_30d: int) -> float | None:
    """Days of FBA cover at the last 30 days' pace; None with no sales."""
    if units_30d <= 0:
        return None
    return round(have / (units_30d / 30.0), 1)


def compute(products: list[dict], have: dict[str, int], fba_skus: dict[str, str],
            force: set[str]) -> list[Line]:
    """One Line per size of every product. See the module docstring for the rules."""
    lines: list[Line] = []
    for product in products:
        parent = product.get("parent_asin")
        target_kg = _num(product.get("ideal_fba"))
        lead = _num(product.get("lead_total"))
        sizes = product.get("sizes") or []

        reasons: dict[str, str] = {}
        weights: dict[str, float] = {}
        basis_kg: dict[str, float] = {}
        for size in sizes:
            asin = size["asin"]
            units = int(size.get("units_30d") or 0)
            weight = _num(size.get("weight")) or 0.0
            if not size.get("active", True):
                reasons[asin] = INACTIVE
            elif weight <= 0:
                reasons[asin] = NO_WEIGHT
            elif not fba_skus.get(asin):
                reasons[asin] = NO_FBA_SKU
            elif asin in force:
                reasons[asin] = FORCE_INCLUDED
                basis_kg[asin] = max(units, FORCE_FLOOR_UNITS) * weight
            elif units < MIN_UNITS_30D:
                reasons[asin] = BELOW_10
            else:
                reasons[asin] = OK
                basis_kg[asin] = units * weight
            weights[asin] = weight

        total_kg = sum(basis_kg.values())
        for size in sizes:
            asin = size["asin"]
            units = int(size.get("units_30d") or 0)
            held = int(have.get(asin, 0) or 0)
            reason = reasons[asin]
            eligible = asin in basis_kg
            if eligible and target_kg is None:
                reason = NO_PROJECTION
            share = basis_kg[asin] / total_kg if eligible and total_kg > 0 else 0.0
            if reason in (OK, FORCE_INCLUDED):
                target = int(round(target_kg * share / weights[asin]))
                to_ship = logic.round_to_10(max(0, target - held)) if target > held else 0
                cover = _cover(held, units)
                urgent = bool(cover is not None and lead and cover < lead)
            else:
                target, to_ship, urgent = 0, 0, False
                cover = _cover(held, units)
            lines.append(Line(asin=asin, parent_asin=parent, target_units=target,
                              have_units=held, share=share, to_ship=to_ship, reason=reason,
                              urgent=urgent, cover_days=cover))
    return lines


def _get(obj, name):
    return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)


def have_units(fba_held: dict[str, int], days: list, stock_read_at: datetime) -> dict[str, int]:
    """FBA held units plus packed boxes that reading cannot contain yet.

    A day is added when it has no invoice (open, submitted or verified: the boxes are on our
    floor), or when it is invoiced but its Amazon shipment was confirmed after the stock read
    (inbound has not caught up). An invoiced day confirmed before the read, or with no
    confirmation time (days from before this field existed), is already in the FBA figure.
    """
    pending = []
    for day in days:
        if not _get(day, "invoice_id"):
            pending.append(day)
            continue
        confirmed = _get(day, "shipment_confirmed_at")
        if confirmed is not None and confirmed > stock_read_at:
            pending.append(day)
    totals = {asin: int(units or 0) for asin, units in fba_held.items()}
    for asin, units in logic.units_by_asin(pending).items():
        totals[asin] = totals.get(asin, 0) + units
    return totals
