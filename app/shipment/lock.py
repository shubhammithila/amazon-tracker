"""Office-hours lock on the packing plan, with an owner emergency unlock (owner, 21 Dec 2026).

Asked for as *"any manual changes in the plan not allowed between 9am-7pm"*, for everyone, *"but
give me a fail safe in case of emergency"*. From 09:00 to 19:00 IST every plan-row write and every
Projections edit that feeds the plan is refused with HTTP 423, in the server, not just on the page.
The nightly update runs at 20:30, so a daytime edit to Projections would only take effect then
anyway; refusing it keeps the screen from showing a target the plan does not follow.

**Not locked**: the warehouse's daytime work. Packing entries, submit/verify/reopen/release,
over-pack approval, shipment creation, invoices and downloads.

The fail-safe is `PlanLockOverride`: owner only, a reason required, 30 minutes, logged and named in
the next morning brief.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import ist
from app.database import get_db
from app.models import PlanLockOverride

LOCK_START = time(9, 0)
LOCK_END = time(19, 0)
OVERRIDE_MINUTES = 30
MESSAGE = "Locked 9 am–7 pm. Use Emergency unlock if needed."


class PlanLocked(Exception):
    """Raised by `require_unlocked`; `app.main` turns it into a 423 with `MESSAGE`."""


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


async def state(db: AsyncSession) -> dict:
    now = _now()
    window = in_locked_window(now)
    override = await active_override(db, now) if window else None
    return {"locked": window and override is None, "in_window": window, "window": "09:00–19:00",
            "override_ends_at": (override.ends_at.isoformat() + "Z") if override else None,
            "override_reason": override.reason if override else None,
            "override_by": override.started_by if override else None}


async def require_unlocked(db: AsyncSession = Depends(get_db)) -> None:
    """FastAPI dependency for every plan write. Raises `PlanLocked` inside the window without a
    live emergency unlock."""
    now = _now()
    if in_locked_window(now) and await active_override(db, now) is None:
        raise PlanLocked()


async def start_override(db: AsyncSession, reason: str, user: str) -> PlanLockOverride:
    now = _utc_naive(_now())
    row = PlanLockOverride(started_at=now, ends_at=now + timedelta(minutes=OVERRIDE_MINUTES),
                           reason=reason, started_by=user or "owner")
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row
