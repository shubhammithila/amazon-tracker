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


PW = "unlock-test-pw"


@pytest.fixture(autouse=True)
def unlock_password(monkeypatch):
    from app import config
    monkeypatch.setenv("PLAN_UNLOCK_PASSWORD", PW)
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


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
    r = await auth_client.post("/shipment/emergency-unlock", json={"reason": "truck leaving early", "password": PW})
    assert r.status_code == 200, r.text
    clock["now"] = at(11, 29, 59)
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is False
    assert (await auth_client.post("/shipment/items", json={"items": []})).status_code != 423
    clock["now"] = at(11, 30)
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is True
    assert (await auth_client.post("/shipment/items", json={"items": []})).status_code == 423


@pytest.mark.anyio
async def test_unlock_needs_reason_and_the_password_not_the_owner_login(clock, auth_client, ops_client):
    # Owner, 26 Dec: "lock unlock bhi daal do password based" - a separate unlock password, so a
    # manager can unlock without the owner's login.
    assert (await auth_client.post("/shipment/emergency-unlock", json={"reason": "  ", "password": PW})).status_code == 400
    assert (await auth_client.post("/shipment/emergency-unlock", json={"reason": "x", "password": "nope"})).status_code == 403
    assert (await auth_client.post("/shipment/emergency-unlock", json={"reason": "x"})).status_code == 403
    assert (await ops_client.post("/shipment/emergency-unlock", json={"reason": "x", "password": PW})).status_code == 200


@pytest.mark.anyio
async def test_second_unlock_while_live_is_refused(clock, auth_client):
    assert (await auth_client.post("/shipment/emergency-unlock", json={"reason": "a", "password": PW})).status_code == 200
    assert (await auth_client.post("/shipment/emergency-unlock", json={"reason": "b", "password": PW})).status_code == 409


@pytest.mark.anyio
async def test_packing_not_locked(clock, auth_client):
    r = await auth_client.post("/shipment/packing/2026-12-22", json={"entries": []})
    assert r.status_code != 423


@pytest.mark.anyio
@pytest.mark.parametrize("method,path,body", [
    ("post", "/projections/save", {"changes": [{"key": "X", "seasonal_impact": 1.2}]}),
    ("post", "/projections/settings", {"global_growth_rate": 0.5}),
    ("post", "/projections/merges", {"child_asin": "B0AAAAAAAA", "family_parent_asin": "B0BBBBBBBB"}),
    ("delete", "/projections/merges/B0AAAAAAAA", None),
])
async def test_projections_edits_are_never_locked(clock, auth_client, method, path, body):
    """Owner, 28 Dec: "projection to kabhi bhi edit kar sakte hain. bas shipments waale me shaam me
    run hoga update." Projections is open all day; only the Shipment plan is locked."""
    kwargs = {"json": body} if body is not None else {}
    r = await getattr(auth_client, method)(path, **kwargs)
    assert r.status_code != 423


@pytest.mark.anyio
async def test_projections_page_shows_no_lock_banner(clock, auth_client):
    r = await auth_client.get("/portfolio-page/projections")
    assert r.status_code == 200
    assert "plan-lock" not in r.text


@pytest.mark.anyio
async def test_unlocked_in_the_evening(clock, auth_client):
    clock["now"] = at(20)
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is False


@pytest.mark.anyio
async def test_no_unlock_password_on_the_server_refuses_with_a_reason(clock, auth_client, monkeypatch):
    from app import config
    monkeypatch.setenv("PLAN_UNLOCK_PASSWORD", "")
    config.get_settings.cache_clear()
    r = await auth_client.post("/shipment/emergency-unlock", json={"reason": "x", "password": ""})
    assert r.status_code == 503 and "PLAN_UNLOCK_PASSWORD" in r.json()["error"]


@pytest.mark.anyio
async def test_lock_ends_an_open_unlock_at_once(clock, auth_client):
    assert (await auth_client.post("/shipment/emergency-unlock", json={"reason": "a", "password": PW})).status_code == 200
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is False
    assert (await auth_client.post("/shipment/lock-now")).status_code == 200
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is True
    assert (await auth_client.post("/shipment/items", json={"items": []})).status_code == 423


@pytest.mark.anyio
async def test_an_evening_lock_holds_until_9_am_then_the_window_takes_over(clock, auth_client):
    clock["now"] = at(20)
    r = await auth_client.post("/shipment/lock-now")
    assert r.status_code == 200
    state = (await auth_client.get("/shipment/lock")).json()
    assert state["locked"] is True and state["manual_until"] and state["manual_by"]
    r = await auth_client.post("/shipment/items", json={"items": []})
    assert r.status_code == 423 and "password" in r.json()["error"].lower()
    clock["now"] = datetime(2026, 12, 23, 8, 59, tzinfo=ist.IST)
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is True
    clock["now"] = datetime(2026, 12, 23, 19, 0, tzinfo=ist.IST)
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is False


@pytest.mark.anyio
async def test_the_password_lifts_an_evening_lock(clock, auth_client):
    clock["now"] = at(20)
    await auth_client.post("/shipment/lock-now")
    r = await auth_client.post("/shipment/emergency-unlock", json={"reason": "fix a row", "password": PW})
    assert r.status_code == 200
    assert (await auth_client.get("/shipment/lock")).json()["locked"] is False
    assert (await auth_client.post("/shipment/items", json={"items": []})).status_code != 423


@pytest.mark.anyio
async def test_anyone_signed_in_may_lock(clock, ops_client):
    clock["now"] = at(20)
    assert (await ops_client.post("/shipment/lock-now")).status_code == 200


def test_the_banner_has_lock_and_unlock_and_asks_for_the_password():
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "templates" / "_plan_lock.html").read_text(encoding="utf-8")
    assert 'id="plan-lock-btn"' in html and 'id="plan-lock-now"' in html
    assert 'type="password"' in html
    assert "/shipment/lock-now" in html
