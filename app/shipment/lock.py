"""Office-hours lock on the packing plan, with an owner emergency unlock (owner, 21 Dec 2026).

Asked for as *"any manual changes in the plan not allowed between 9am-7pm"*, for everyone, *"but
give me a fail safe in case of emergency"*. From 09:00 to 19:00 IST every plan-row write and every
Projections edit that feeds the plan is refused with HTTP 423, in the server, not just on the page.
The nightly update runs at 20:30, so a daytime edit to Projections would only take effect then
anyway; refusing it keeps the screen from showing a target the plan does not follow.

**Not locked**: the warehouse's daytime work. Packing entries, submit/verify/reopen/release,
over-pack approval, shipment creation, invoices and downloads.

The fail-safe is `PlanLockOverride`: a reason and the unlock password (`PLAN_UNLOCK_PASSWORD`, not
a login, since 26 Dec 2026), 30 minutes, logged and named in the next morning brief.

**Lock now** (26 Dec 2026): closes an open unlock at once and, outside the window, locks the plan
until the password lifts it or 09:00 IST, when the window takes over. Stored as one
`portfolio_settings` row (`MANUAL_KEY`), so it needs no table of its own.
"""
from __future__ import annotations

import json
from datetime import datetime, time, timedelta

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import ist
from app.database import get_db
from app.models import PlanLockOverride, PortfolioSettings

LOCK_START = time(9, 0)
LOCK_END = time(19, 0)
OVERRIDE_MINUTES = 30
MESSAGE = "Locked 9 am–7 pm. Use Emergency unlock if needed."
MANUAL_MESSAGE = "Plan locked by {by} until 9 am. Unlock with the password if needed."
MANUAL_KEY = "plan_manual_lock"


class PlanLocked(Exception):
    """Raised by `require_unlocked`; `app.main` turns it into a 423 with its message."""

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)
        self.message = message


def _now() -> datetime:
    """The current IST instant. One seam, so tests can freeze the lock's clock alone."""
    return ist.now()


def in_locked_window(now_ist: datetime) -> bool:
    """09:00:00 is locked, 19:00:00 is not."""
    t = now_ist.astimezone(ist.IST).time()
    return LOCK_START <= t < LOCK_END


def _utc_naive(now_ist: datetime) -> datetime:
    """Stored timestamps are naive UTC (SQLAlchemy drops tzinfo)."""
    return (now_ist.astimezone(ist.IST) - ist.IST_OFFSET).replace(tzinfo=None)


async def active_override(db: AsyncSession, now_ist: datetime | None = None) -> PlanLockOverride | None:
    now = _utc_naive(now_ist or _now())
    return (await db.execute(
        select(PlanLockOverride)
        .where(PlanLockOverride.started_at <= now, PlanLockOverride.ends_at > now,
               PlanLockOverride.ended_at.is_(None))
        .order_by(PlanLockOverride.id.desc()))).scalars().first()


async def _manual_row(db: AsyncSession) -> PortfolioSettings | None:
    return (await db.execute(select(PortfolioSettings)
                             .where(PortfolioSettings.name == MANUAL_KEY))).scalars().first()


async def manual_lock(db: AsyncSession, now_ist: datetime | None = None) -> dict | None:
    """The live "Lock now" ({"until": naive UTC, "by"}), or None once it has run out or been lifted."""
    row = await _manual_row(db)
    try:
        value = json.loads(row.value_json) if row and row.value_json else None
        until = datetime.fromisoformat(value["until"]) if value and value.get("until") else None
    except (ValueError, TypeError, KeyError):
        return None
    if until is None or until <= _utc_naive(now_ist or _now()):
        return None
    return {"until": until, "by": value.get("by") or "owner"}


async def _set_manual(db: AsyncSession, until: datetime | None, user: str) -> None:
    row = await _manual_row(db)
    if row is None:
        row = PortfolioSettings(name=MANUAL_KEY)
        db.add(row)
    row.value_json = json.dumps({"until": until.isoformat() if until else None, "by": user or "owner"})
    row.updated_by = (user or "owner")[:50]
    row.updated_at = datetime.utcnow()
    await db.commit()


async def state(db: AsyncSession) -> dict:
    now = _now()
    window = in_locked_window(now)
    override = await active_override(db, now) if window else None
    manual = None if override else await manual_lock(db, now)
    return {"locked": bool((window and override is None) or manual), "in_window": window,
            "window": "09:00–19:00",
            "override_ends_at": (override.ends_at.isoformat() + "Z") if override else None,
            "override_reason": override.reason if override else None,
            "override_by": override.started_by if override else None,
            "manual_until": (manual["until"].isoformat() + "Z") if manual else None,
            "manual_by": manual["by"] if manual else None}


async def require_unlocked(db: AsyncSession = Depends(get_db)) -> None:
    """FastAPI dependency for every plan write. Raises `PlanLocked` inside the window without a
    live emergency unlock, and whenever a "Lock now" is in force."""
    now = _now()
    if in_locked_window(now):
        if await active_override(db, now) is None:
            raise PlanLocked()
        return
    manual = await manual_lock(db, now)
    if manual:
        raise PlanLocked(MANUAL_MESSAGE.format(by=manual["by"]))


def _next_window_start(now_ist: datetime) -> datetime:
    """The next 09:00 IST, as naive UTC."""
    local = now_ist.astimezone(ist.IST)
    start = local.replace(hour=LOCK_START.hour, minute=LOCK_START.minute, second=0, microsecond=0)
    if local >= start:
        start += timedelta(days=1)
    return _utc_naive(start)


async def lock_now(db: AsyncSession, user: str) -> None:
    """End any open unlock; outside the window, also lock until 09:00 (then the window holds)."""
    now = _now()
    override = await active_override(db, now)
    if override is not None:
        override.ended_at = _utc_naive(now)
        await db.commit()
    if not in_locked_window(now):
        await _set_manual(db, _next_window_start(now), user)


async def lift_manual(db: AsyncSession, user: str) -> None:
    await _set_manual(db, None, user)


async def start_override(db: AsyncSession, reason: str, user: str) -> PlanLockOverride:
    now = _utc_naive(_now())
    row = PlanLockOverride(started_at=now, ends_at=now + timedelta(minutes=OVERRIDE_MINUTES),
                           reason=reason, started_by=user or "owner")
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row
