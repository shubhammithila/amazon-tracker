"""Plan edits are locked 9 am-7 pm IST, with an owner emergency unlock (owner, 21 Dec 2026).

Asked for as *"any manual changes in the plan not allowed between 9am-7pm"* and *"everyone. but give
me a fail safe in case of emergency"*. The warehouse's own daytime work (packing, verify, shipments,
invoices) is never locked.
"""
from datetime import datetime

import pytest

from app import ist
from app.shipment import lock

pytestmark = pytest.mark.regression
MSG = "Locked 9 am–7 pm. Use Emergency unlock if needed."


def at(h, m=0, s=0):
    return datetime(2026, 12, 22, h, m, s, tzinfo=ist.IST)


@pytest.fixture
def clock(monkeypatch):
    state = {"now": at(11)}
    monkeypatch.setattr(lock, "_now", lambda: state["now"])
    return state


def test_window_edges():
    assert lock.in_locked_window(at(8, 59, 59)) is False
    assert lock.in_locked_window(at(9)) is True
    assert lock.in_locked_window(at(18, 59, 59)) is True
    assert lock.in_locked_window(at(19)) is False


@pytest.mark.anyio
async def test_locked_write_returns_423_with_message(clock, auth_client):
    r = await auth_client.post("/shipment/items", json={"items": []})
    assert r.status_code == 423 and r.json()["error"] == MSG


@pytest.mark.anyio
async def test_unlock_opens_30_minutes(clock, auth_client):
    r = await auth_client.post("/shipment/emergency-unlock", json={"reason": "truck leaving early"})
    assert r.status_code == 200, r.text
    clock["now"] = at(11, 29, 59)
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is False
    assert (await auth_client.post("/shipment/items", json={"items": []})).status_code != 423
    clock["now"] = at(11, 30)
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is True
    assert (await auth_client.post("/shipment/items", json={"items": []})).status_code == 423


@pytest.mark.anyio
async def test_unlock_needs_reason_and_admin(clock, auth_client, ops_client):
    assert (await auth_client.post("/shipment/emergency-unlock", json={"reason": "  "})).status_code == 400
    assert (await ops_client.post("/shipment/emergency-unlock", json={"reason": "x"})).status_code in (303, 403)


@pytest.mark.anyio
async def test_second_unlock_while_live_is_refused(clock, auth_client):
    assert (await auth_client.post("/shipment/emergency-unlock", json={"reason": "a"})).status_code == 200
    assert (await auth_client.post("/shipment/emergency-unlock", json={"reason": "b"})).status_code == 409


@pytest.mark.anyio
async def test_packing_not_locked(clock, auth_client):
    r = await auth_client.post("/shipment/packing/2026-12-22", json={"entries": []})
    assert r.status_code != 423


@pytest.mark.anyio
async def test_projections_save_locked(clock, auth_client):
    r = await auth_client.post("/projections/save", json={"changes": [{"key": "X", "stock_markup": 2}]})
    assert r.status_code == 423


@pytest.mark.anyio
async def test_unlocked_in_the_evening(clock, auth_client):
    clock["now"] = at(20)
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is False
