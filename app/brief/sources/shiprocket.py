"""Morning brief: Shiprocket orders stuck before dispatch, open NDRs, and RTOs. Read-only.

Login is the documented external-API one (email + password of an API user). The token and password
never leave this function: the section holds only order numbers and counts.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from app import ist
from app.config import get_settings

BASE = "https://apiv2.shiprocket.in/v1/external"
PICKUP_PENDING = {"PICKUP SCHEDULED", "READY TO SHIP", "PICKUP QUEUED"}
MAX_PAGES = 10
LOOKBACK_DAYS = 8


def _when(value) -> datetime | None:
    """Shiprocket returns IST wall-clock strings like "19 Nov 2026, 03:30 AM" (sometimes ISO)."""
    if not value:
        return None
    s = str(value).strip()
    for fmt in ("%d %b %Y, %I:%M %p", "%Y-%m-%d %H:%M:%S", "%d %b %Y %I:%M %p"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=ist.IST).astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=ist.IST).astimezone(timezone.utc)
    except ValueError:
        return None


def _shipment(order: dict) -> dict:
    ships = order.get("shipments") or []
    if isinstance(ships, dict):
        return ships
    return (ships[0] or {}) if ships else {}


def _awb(order: dict) -> str:
    return str(_shipment(order).get("awb") or "")


async def shiprocket(*, client: httpx.AsyncClient, now_utc: datetime) -> dict:
    s = get_settings()
    if not s.shiprocket_configured:
        raise RuntimeError("Shiprocket not configured")
    login = await client.post(f"{BASE}/auth/login", json={"email": s.shiprocket_email,
                                                            "password": s.shiprocket_password})
    if login.status_code != 200:
        raise RuntimeError(f"Shiprocket login failed: HTTP {login.status_code}")
    head = {"Authorization": f"Bearer {login.json().get('token')}"}

    orders: list[dict] = []
    oldest = now_utc - timedelta(days=LOOKBACK_DAYS)
    for page in range(1, MAX_PAGES + 1):
        r = await client.get(f"{BASE}/orders", params={"per_page": 100, "page": page}, headers=head)
        r.raise_for_status()
        body = r.json()
        batch = body.get("data") or []
        orders += batch
        total = ((body.get("meta") or {}).get("pagination") or {}).get("total_pages") or 1
        created = [w for w in (_when(o.get("created_at")) for o in batch) if w]
        if page >= total or not batch or (created and min(created) < oldest):
            break

    unassigned, pending = [], []
    y = (ist.to_ist(now_utc).date() - timedelta(days=1))
    rto_by_day: dict[str, int] = {}
    for o in orders:
        status = str(o.get("status") or "").upper()
        created = _when(o.get("created_at"))
        ref = str(o.get("channel_order_id") or o.get("id"))
        if status == "NEW" and not _awb(o) and created and now_utc - created > timedelta(hours=24):
            unassigned.append(ref)
        # Pickup age runs from when the courier was booked (awb_assign_date), not from the order:
        # an order booked this morning after waiting days for a courier is not a late pickup.
        booked = _when(_shipment(o).get("awb_assign_date")) or created
        if status in PICKUP_PENDING and booked and now_utc - booked > timedelta(hours=48):
            pending.append(ref)
        if status.startswith("RTO"):
            upd = _when(o.get("updated_at")) or created
            if upd:
                day = ist.to_ist(upd).date().isoformat()
                rto_by_day[day] = rto_by_day.get(day, 0) + 1
    prior = [(y - timedelta(days=n)).isoformat() for n in range(1, 8)]

    ndr_open = 0
    try:
        n = await client.get(f"{BASE}/ndr/all", headers=head)
        if n.status_code == 200:
            ndr_open = len(n.json().get("data") or [])
    except httpx.HTTPError:
        pass
    return {"unassigned_24h": unassigned, "pickup_pending_48h": pending, "ndr_open": ndr_open,
            "rto_y": rto_by_day.get(y.isoformat(), 0),
            "rto_7d_avg": sum(rto_by_day.get(d, 0) for d in prior) / 7}
