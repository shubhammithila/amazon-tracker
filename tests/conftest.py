"""Shared pytest fixtures for the Amazon Tracker test suite.

Two constraints drive the layout here:

1. ``app/database.py`` builds the engine at *import* time from
   ``get_settings()``, which is ``@lru_cache``d. So the test database URL has to
   be in the environment before anything under ``app.`` is imported — hence the
   os.environ writes at module top, above the app imports.

2. ``app/main.py`` and ``app/routers/auth.py`` mount ``static/`` and
   ``templates/`` by relative path, so pytest must run with the repo root as the
   working directory. ``_chdir_to_repo_root`` enforces that instead of letting
   it fail confusingly later.
"""
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Run from the repo root so Jinja2Templates(directory="templates") resolves.
os.chdir(REPO_ROOT)
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Point the app at an in-memory database and away from the developer's .env
# BEFORE importing app modules. A shared-cache in-memory URL keeps every
# connection in one database while staying off disk, so a test run can never
# touch tracker.db.
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///file:testdb?mode=memory&cache=shared&uri=true"
os.environ["APP_PASSWORD"] = "test-password"
os.environ["OPS_PASSWORD"] = "test-ops-password"
os.environ["SECRET_KEY"] = "test-secret-key-not-used-in-production"
os.environ["SCHEDULER_ENABLED"] = "false"  # never start cron jobs during tests
os.environ["DATA_RETENTION_DAYS"] = "90"

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import Base, engine, async_session  # noqa: E402
from app.main import app  # noqa: E402
from app.routers.auth import SESSION_COOKIE, serializer  # noqa: E402


@pytest.fixture(scope="session")
def settings():
    return get_settings()


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest_asyncio.fixture
async def db_schema():
    """Create every table, hand control to the test, then drop them all.

    Per-test rather than per-session: several tests assert on absolute row
    counts, and leaking rows between them would make failures depend on
    execution order.
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture
async def db(db_schema):
    """An AsyncSession for arranging fixtures and asserting on stored rows."""
    async with async_session() as session:
        yield session


@pytest_asyncio.fixture
async def read_committed():
    """Read committed state in a brand-new session. Use this for assertions.

    Why this exists rather than just reusing the ``db`` fixture: ``db`` holds its
    own read transaction and its own identity map. When a test drives the app over
    HTTP, the app commits in a *different* session — so a later read through ``db``
    can still return the pre-request values and the assertion fails (or, worse,
    passes) for a reason that has nothing to do with the code under test.

    ``expire_all()`` and ``rollback()`` are not the fix. They mark the ORM objects
    expired, and then merely *touching* one of their attributes has to go back to
    the database; outside an ``await`` async SQLAlchemy raises MissingGreenlet.

    So: arrange with ``db``, assert through this. The callable receives a fresh
    session as its first argument::

        items = await read_committed(repository.load_plan_items, plan.id)
    """
    async def _read(fn, *args, **kwargs):
        async with async_session() as session:
            return await fn(session, *args, **kwargs)

    return _read


@pytest_asyncio.fixture
async def count_rows():
    """Count committed rows of a model, in a fresh session.

    ``await count_rows(ShipmentPackingDay, plan_id=7)``. Keyword arguments become
    equality filters. Same reasoning as ``read_committed`` — several tests assert
    "exactly one row exists", which is only meaningful against committed state.
    """
    from sqlalchemy import func as sa_func
    from sqlalchemy import select as sa_select

    async def _count(model, **filters):
        stmt = sa_select(sa_func.count()).select_from(model)
        for column, value in filters.items():
            stmt = stmt.where(getattr(model, column) == value)
        async with async_session() as session:
            result = await session.execute(stmt)
            return int(result.scalar() or 0)

    return _count


@pytest_asyncio.fixture
async def client(db_schema):
    """Unauthenticated HTTP client.

    follow_redirects stays False on purpose: the auth boundary is expressed as a
    303 to /login, and following it would turn every rejection into a 200.
    """
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", follow_redirects=False
    ) as ac:
        yield ac


@pytest.fixture
def session_cookie():
    """A validly signed session cookie, minted the same way /login does."""
    return serializer.dumps({"authenticated": True})


@pytest_asyncio.fixture
async def auth_client(db_schema, session_cookie):
    """HTTP client carrying a valid session cookie."""
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", follow_redirects=False
    ) as ac:
        ac.cookies.set(SESSION_COOKIE, session_cookie)
        yield ac


@pytest.fixture
def ops_cookie():
    """A validly signed cookie carrying the ops role.

    Contrast with ``session_cookie``, which is the pre-roles payload and must
    therefore still resolve to admin.
    """
    return serializer.dumps({"authenticated": True, "role": "ops"})


@pytest_asyncio.fixture
async def ops_client(db_schema, ops_cookie):
    """HTTP client authenticated as the operations employee."""
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", follow_redirects=False
    ) as ac:
        ac.cookies.set(SESSION_COOKIE, ops_cookie)
        yield ac


#: The canonical order the fixture's DEFAULT_ITEMS must come back in:
#: brand → category → product → weight → ASIN.
#:
#:   B0AAA00002  MF · P1 Sattu · chana sattu · 0.5kg
#:   B0AAA00001  MF · P1 Sattu · chana sattu · 1.0kg
#:   B0BBB00001  MF · P1 Sattu · jau sattu   · 1.0kg
#:   B0CCC00001  HF · P6 Rest  · aloe vera juice
#:
#: Shared so the ordering tests, the document tests and the download tests all
#: assert against ONE list. They previously each hardcoded their own copy, which
#: is three places to update and three chances to update only two.
CANONICAL_ORDER = ["B0AAA00002", "B0AAA00001", "B0BBB00001", "B0CCC00001"]


@pytest_asyncio.fixture
async def plan_factory(db):
    """Create a shipment plan with items, via the real repository.

    Goes through ``repository.create_plan`` rather than inserting rows directly so
    the tests exercise the same write path the app uses — including the casefolded
    ``sort_product`` the ORDER BY joins on and the ``brand_rank`` it sorts by. A
    test that hand-built rows could pass while the real code stored them wrongly.

    **Creates an ACTIVE plan by default.** ``create_plan`` now defaults to `draft`
    (the owner edits before the warehouse sees it), but almost every test here is
    about packing, which only works against an active plan. Tests that care about
    the draft workflow pass ``status="draft"`` explicitly.

    The items are chosen so several ordering properties are observable at once:

    * **Category beats alphabet.** 'aloe vera juice' sorts first alphabetically
      but is P6 Rest, so it must land LAST. If category ranking were dropped it
      would jump to the front and the ordering tests would fail loudly.
    * **Brand beats everything.** That same row is the only HF row, so it also
      proves Mithila Foods comes first.
    * **Product above weight.** The two 'chana sattu' rows (0.5kg, 1kg) must be
      adjacent and in weight order.
    * **Case-insensitivity.** SQLite's default collation is binary, so every
      capital sorts before every lowercase. 'jau sattu' is lowercase and must
      still sit among the capitalised 'Chana Sattu' rows; dropping the casefold
      moves it and the ordering tests fail.
    """
    from app.shipment import repository

    DEFAULT_ITEMS = [
        {"asin": "B0AAA00001", "item": "Chana Sattu", "weight": 1.0,
         "brand": "MF", "fba_sku": "MF-CH-1KG", "shipment_plan": 500, "deficit": 480},
        {"asin": "B0AAA00002", "item": "Chana Sattu", "weight": 0.5,
         "brand": "MF", "fba_sku": "MF-CH-500G", "shipment_plan": 300, "deficit": 290},
        {"asin": "B0BBB00001", "item": "jau sattu", "weight": 1.0,
         "brand": "MF", "fba_sku": "MF-JAU-1KG", "shipment_plan": 200, "deficit": 150},
        # Lowercase AND alphabetically first AND the only HF row AND category
        # P6 — so it must come last. See the docstring.
        {"asin": "B0CCC00001", "item": "aloe vera juice", "weight": 2.0,
         "brand": "HF", "fba_sku": "HF-ALOE-2L", "shipment_plan": 0, "deficit": -50},
    ]

    async def _make(
        items=None, multiplier=5.0, min_cartons=25, min_units=500,
        status=repository.STATUS_ACTIVE,
    ):
        return await repository.create_plan(
            db,
            items if items is not None else [dict(i) for i in DEFAULT_ITEMS],
            multiplier=multiplier,
            min_cartons=min_cartons,
            min_units=min_units,
            status=status,
        )

    return _make


@pytest.fixture(autouse=True)
def no_live_product_sheet(request, monkeypatch):
    """Stop the test suite reading the real Google Sheet.

    ``POST /shipment/generate`` builds its product list from the MRP master sheet.
    Left unmocked, every generate test would make a live network call to a Google
    document — slow, flaky offline, and worst of all it makes the suite's results
    depend on a spreadsheet somebody edits by hand: a product deactivated on Tuesday
    would break unrelated tests on Wednesday.

    Autouse and returning **nothing**, so the default is "no sheet data, filter
    nothing" and every pre-existing generate test keeps asserting what it was written
    to assert — the plan falls back to product_families.json exactly as before.

    **Both entry points are patched, and that matters.** When the router moved from
    ``load_active_flags`` to ``load_catalogue``, this fixture still stubbed only the
    old one — so the suite quietly went back to fetching the live sheet on every
    generate test, and one test began failing because the sheet marks its second ASIN
    inactive. Patching only the function you happen to remember is how a stub silently
    stops covering the thing it exists to cover.

    ``@pytest.mark.real_catalogue`` opts out. tests/test_shipment_catalogue.py needs
    the genuine functions — testing their fallbacks is the entire point of that file —
    and fakes httpx underneath them instead.
    """
    from app.shipment import catalogue as _catalogue
    _catalogue.clear_memo()
    if request.node.get_closest_marker("real_catalogue"):
        return

    async def _no_flags():
        return {}, None

    async def _no_catalogue(**_kwargs):
        return {}, None, "none"

    monkeypatch.setattr(
        "app.shipment.catalogue.load_active_flags", _no_flags, raising=True
    )
    monkeypatch.setattr(
        "app.shipment.catalogue.load_catalogue", _no_catalogue, raising=True
    )


@pytest.fixture
def valid_invoice_payload():
    """The minimum payload /invoice/save should accept.

    Kept in one place so the validation tests can subtract fields from a known
    good baseline rather than each guessing at what "valid" means.
    """
    return {
        "details": {
            "shipment_id": "FBA15TEST001",
            "date": "2026-07-30",
            "fc_code": "ISK3",
            "place_of_supply": "Maharashtra",
            "transporter": "VRL Logistics",
        },
        "supplier": {"gstin": "20AAFCF9848M1Z7"},
        "recipient": {"gstin": "27AAFCF9848M1ZT"},
        "items": [
            {"description": "Chana Sattu 1kg", "quantity": 10, "rate": 100.0, "gst_rate": 5},
            {"description": "Jau Sattu 500g", "quantity": 4, "rate": 60.0, "gst_rate": 5},
        ],
    }


@pytest_asyncio.fixture(autouse=True)
async def reset_scrape_state():
    """Reset the module-level scrape state around every test.

    ``app/scraper/engine.py`` exposes a single global ``scrape_state`` shared by
    the manual route, the scheduler and the WebSocket. Without this, a test that
    leaves ``running=True`` makes later tests fail for the wrong reason.
    """
    from app.scraper.engine import scrape_state

    scrape_state.reset()
    yield
    scrape_state.reset()


@pytest.fixture
def no_spapi_credentials(monkeypatch):
    """Force the "Amazon API not set up" state, whatever the machine's .env says.

    Two tests assert what happens with no credentials, and they previously relied on the
    machine simply not having any. That held until a local .env was added for live SP-API
    testing, at which point they failed for a reason unrelated to the code they cover — a
    test whose result depends on an untracked file is not a test.

    Cleared through the settings cache rather than the environment alone, because
    ``get_settings`` is ``lru_cache``d and a stale instance would keep the real values.
    """
    from app import config

    monkeypatch.setenv("SP_API_CLIENT_ID", "")
    monkeypatch.setenv("SP_API_CLIENT_SECRET", "")
    monkeypatch.setenv("SP_API_REFRESH_TOKEN", "")
    config.get_settings.cache_clear()
    try:
        yield
    finally:
        config.get_settings.cache_clear()


@pytest.fixture(autouse=True)
def no_live_bedrock(monkeypatch):
    """**No test may call Amazon Bedrock.** The developer's .env holds a real key, so without this a
    test reaching `/portfolio/ask` would make a live, billed call and pass or fail on the network."""
    async def refuse(**kwargs):
        raise AssertionError("a test tried to call Bedrock for real; pass a fake `converse`")
    monkeypatch.setattr("app.assistant.bedrock.converse", refuse)


@pytest.fixture(autouse=True)
def fresh_payload_caches():
    """Every in-memory payload cache starts empty. They are keyed by a data version, and two tests
    that both start from an empty database share a version, so a cached answer from one would be
    served to the next."""
    from app.projections import service as projections_service
    from app.repeat import service as repeat_service, value_service
    from app.routers import portfolio as portfolio_router
    portfolio_router.clear_dashboard_cache()
    repeat_service._CACHE.clear()
    value_service._CACHE.clear()
    projections_service._CACHE.clear()
    from app.routers import ads_growth
    ads_growth._kinds_cache.update(version=None, map=None)
    yield


@pytest.fixture(autouse=True)
def no_live_product_ads(monkeypatch):
    """**No test may list Amazon's product ads for real.** The developer .env holds live Advertising
    API credentials, and every ads refresh reads the product-ad list. A test that wants the real
    function's paging logic calls it with a fake client: it is kept as `fetch_product_ads_live`."""
    from app.ads import spapi_ads

    async def none(*args, **kwargs):
        return []
    monkeypatch.setattr(spapi_ads, "fetch_product_ads_live", spapi_ads.fetch_product_ads,
                        raising=False)
    monkeypatch.setattr(spapi_ads, "fetch_product_ads", none)
    # The negatives list too (search-term rules), read by every ads refresh.
    monkeypatch.setattr(spapi_ads, "fetch_negatives_live", spapi_ads.fetch_negatives, raising=False)
    monkeypatch.setattr(spapi_ads, "fetch_negatives", none)


@pytest.fixture(autouse=True)
def no_live_growth(monkeypatch):
    """**No test may reach Amazon from Keyword growth.** Its reads (suggestions, autocomplete, an ad
    group's live targeting, the Catalog API) and its create writer refuse unless a test fakes them; the
    real ones stay reachable as `<name>_live` for tests that drive them with a fake client."""
    from app.ads import pages, spapi_ads

    def refuse(name):
        async def fake(*args, **kwargs):
            raise AssertionError(f"a test reached Amazon through {name}; fake it")
        return fake
    for name in ("fetch_sp_keyword_suggestions", "fetch_sb_keyword_suggestions",
                 "fetch_product_target_suggestions", "fetch_autocomplete", "fetch_group_targeting",
                 "create_targeting"):
        monkeypatch.setattr(spapi_ads, f"{name}_live", getattr(spapi_ads, name), raising=False)
        monkeypatch.setattr(spapi_ads, name, refuse(name))
    monkeypatch.setattr(pages, "fetch_catalog_live", pages.fetch_catalog, raising=False)
    monkeypatch.setattr(pages, "fetch_catalog", refuse("fetch_catalog"))


@pytest.fixture(autouse=True)
def no_live_listings(monkeypatch):
    """**No test may request Amazon's listings report for real** (the developer .env is live, and the
    Ads refresh reads it). The real function is kept as `fetch_live` for a test with a fake client."""
    from app.ads import listings

    async def refuse(*args, **kwargs):
        raise listings.ListingsFailed("tests never call Amazon")
    monkeypatch.setattr(listings, "fetch_live", listings.fetch, raising=False)
    monkeypatch.setattr(listings, "fetch", refuse)


@pytest.fixture(autouse=True)
def no_live_inventory(monkeypatch):
    """**No test may read Amazon's FBA Inventory API for real.** The developer .env holds live SP-API
    credentials and generating a shipment plan reads stock first; a test passes a fake `get`."""
    async def refuse(path, params):
        raise RuntimeError("tests never call Amazon: pass a fake `get`")
    monkeypatch.setattr("app.inventory.fetch._live_get", refuse)


@pytest.fixture(autouse=True)
def unlocked_clock(monkeypatch):
    """The plan lock (`app.shipment.lock`) refuses plan writes 09:00-19:00 IST. Every test runs at
    20:00 IST on the lock's clock unless it sets its own, so a suite run in office hours does not
    turn every plan-write test into a 423. `tests/test_plan_lock.py` overrides this."""
    from datetime import datetime
    from app import ist
    from app.shipment import lock
    monkeypatch.setattr(lock, "_now", lambda: datetime(2026, 12, 22, 20, 0, tzinfo=ist.IST))
