"""The hold lifecycle over HTTP: open → held → combined → released → verified.

Requirement 9 in the owner's words:

    "sometimes what happens is when the packing is less say 20 cartons and 400
    units, we do not create a shipment, instead we combine it with next day
    packing and then create a shipment."

``tests/test_shipment_logic.py`` pins the arithmetic and
``tests/test_shipment_plan_db.py`` pins the single-day hold. What is left, and
what this file covers, is the sentence's *second half* travelling all the way
through the API — because that is where it was actually missing.

``is_held`` judges one day in isolation, which is correct: a small Tuesday must
be held too, not shipped short. But per-day judgement alone gives the combining
half of the instruction no trigger. Monday is held, Tuesday is held, together
they are a shipment, and nothing anywhere said so. Held stock then accumulated
until somebody happened to add the columns up. ``logic.carry_over`` answers the
question ``is_held`` structurally cannot ("is the *backlog* shippable now?") and
the tests below check the API actually reports it.

Two properties matter more than the rest and are easy to lose in a refactor:

* **The prompt never acts.** ``carry_over.clears`` going true must not change a
  single status. A big backlog may still be worth holding for a fuller truck, so
  releasing stays the owner's decision — the app's job is only to make the
  situation impossible to miss.
* **Held stock cannot vanish.** ``/active`` shows only the active plan, so a day
  held on Saturday would silently drop off every screen when Monday's plan is
  generated. The boxes are real. Generating warns.

Database reads go through ``read_committed`` for the reason given at the top of
tests/test_shipment_plan_db.py: the ``db`` fixture holds its own transaction, so
reading through it after an HTTP request can return pre-request values and make
a broken write look successful.
"""
import pytest

from app.shipment import logic, repository

pytestmark = pytest.mark.regression

#: One SKU from the plan_factory default items, planned 500 units.
ASIN = "B0AAA00001"

MONDAY = "2026-07-30"
TUESDAY = "2026-07-31"
WEDNESDAY = "2026-08-01"


async def _pack(client, pack_date, units, cartons, asin=ASIN):
    """Record and submit a day. Returns the submit response body.

    ``cartons`` is posted at the top level of the body, not inside the entry: it is
    the whole day's box count. A carton holds whatever was being packed when it was
    filled, so it cannot be attributed to one ASIN.
    """
    r = await client.post(
        f"/shipment/packing/{pack_date}",
        json={"entries": [{"asin": asin, "units": units}], "cartons": cartons},
    )
    assert r.status_code == 200, r.text
    r = await client.post(f"/shipment/packing/{pack_date}/submit")
    assert r.status_code == 200, r.text
    return r.json()


async def _carry_over(client):
    r = await client.get("/shipment/active")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "carry_over" in body, (
        "/shipment/active no longer reports carry_over — the owner would have to "
        "add the held day columns up by hand every morning"
    )
    return body["carry_over"]


# ─── The combining half of requirement 9 ─────────────────────────────────────

async def test_verifying_a_held_day_also_clears_it_from_the_backlog(
    auth_client, ops_client, plan_factory
):
    """Verifying IS the owner deciding the units are good — one click, not two.

    Requiring release-then-verify would be two clicks for one decision, so
    /verify accepts a held day directly. The backlog must reflect that, or the
    page would keep advertising a hold the owner has already resolved.
    """
    await plan_factory()
    await _pack(ops_client, MONDAY, 400, 20)

    r = await auth_client.post(f"/shipment/packing/{MONDAY}/verify")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == logic.STATUS_VERIFIED

    carry = await _carry_over(auth_client)
    assert carry["days"] == 0, "a verified day is still being reported as held"
    assert carry["units"] == 0


# ─── Held stock must not silently vanish when the plan rolls over ────────────

def _csvs(rows):
    """The (sales, stock) CSV pair. rows: [(asin, units_sold, sku)]."""
    sales = "(Child) ASIN,Units Ordered\n" + "".join(
        f"{asin},{units}\n" for asin, units, _ in rows
    )
    stock = "asin,sku,afn-fulfillable-quantity\n" + "".join(
        f"{asin},{sku},0\n" for asin, _, sku in rows
    )
    return {
        "sales_csv": ("sales.csv", sales.encode(), "text/csv"),
        "stock_csv": ("stock.csv", stock.encode(), "text/csv"),
    }


@pytest.fixture
def real_asin():
    """An ASIN the generate route will actually emit a row for."""
    from app.routers.shipment import FAMILIES

    asins = sorted(FAMILIES)
    assert asins, "product_families.json is empty"
    return asins[0]


async def test_generating_over_a_clean_plan_warns_about_nothing(
    auth_client, ops_client, plan_factory, real_asin
):
    """No cry-wolf. A submitted day is going out; it is not abandoned stock.

    If every rollover warned, the warning would be ignored by the second week and
    the one that mattered would be missed with it.
    """
    await plan_factory()
    await _pack(ops_client, MONDAY, 900, 40)  # clears both thresholds

    r = await auth_client.post(
        "/shipment/generate",
        files=_csvs([(real_asin, 100, "SKU-1")]),
        data={"multiplier": "5"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["abandoned_holds"] == [], (
        "a submitted day was reported as abandoned held stock"
    )


async def test_the_first_ever_plan_does_not_warn(auth_client, real_asin):
    """There is no previous plan to have left anything on. Must not 500."""
    r = await auth_client.post(
        "/shipment/generate",
        files=_csvs([(real_asin, 100, "SKU-1")]),
        data={"multiplier": "5"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["abandoned_holds"] == []


async def test_the_finalised_plan_starts_with_an_empty_backlog(
    auth_client, ops_client, plan_factory, real_asin
):
    """Once the new plan IS active, the old plan's holds must not follow it.

    Leaking them would be worse than saying nothing: the owner would be prompted
    to release days that are not even on the plan he is looking at. The
    abandoned-holds warning at generate is what tells him about them instead.
    """
    await plan_factory()
    await _pack(ops_client, MONDAY, 400, 20)

    r = await auth_client.post(
        "/shipment/generate",
        files=_csvs([(real_asin, 100, "SKU-1")]),
        data={"multiplier": "5"},
    )
    new_id = r.json()["plan"]["id"]
    r = await auth_client.post(f"/shipment/plan/{new_id}/finalise")
    assert r.status_code == 200, r.text

    carry = await _carry_over(auth_client)
    assert carry["days"] == 0, "the old plan's held days leaked into the new plan"
    assert carry["clears"] is False


