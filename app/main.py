import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.shipment.lock import PlanLocked
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from sqlalchemy import inspect as sa_inspect

from app.config import get_settings
from app.database import engine, Base, async_session
from app import permissions
from app.routers import (
    admin_users, ads, ads_coverage, ads_growth, ads_negatives, analytics, assistant, auth, invoice, keywords, orders, portfolio, product_prices, products,
    projections, repeat, scrape, shipment, ws,
)
from app.routers.auth import (
    ForbiddenException,
    RedirectException,
    _landing,
    require_admin_grant,
    require_area,
    require_packing,
    resolve_grant,
)
from app.scheduler import setup_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── Refuse to start without a session signing key. ───────────────────────────
    #
    # `secret_key` signs the session cookie, and a cookie carrying no role resolves to
    # ADMIN by design — that is what keeps every pre-existing session and test fixture
    # working. So a guessable signing key is not a weak password, it is a complete
    # authentication bypass: anyone holding the key mints an admin session without ever
    # touching the login form.
    #
    # It used to default to the literal "change-me-in-production-use-random-bytes" in a
    # PUBLIC repository, so any deployment that never set SECRET_KEY was signing with a
    # value anyone could read. Failing at startup is the only safe behaviour: a warning in
    # a log nobody reads is how that survives for months, and deploy/update-ec2.sh checks
    # the app over HTTP after restarting, so a refusal here surfaces at once and rolls the
    # deploy back rather than going live.
    if not settings.secret_key:
        raise RuntimeError(
            "SECRET_KEY is not set. It signs the session cookie, and a cookie with no "
            "role resolves to admin — so this is a full authentication bypass, not a "
            "degraded mode. Generate one with:\n"
            '  python -c "import secrets; print(secrets.token_hex(32))"\n'
            "then add it to .env as SECRET_KEY=..."
        )

    # create_all() only ever CREATEs missing tables — it never ALTERs an existing one.
    # Relying on it silently skipped new columns (products.use_by), which 500'd the whole
    # /products router. Alembic owns the schema; run `alembic upgrade head` before start.
    #
    # **It now runs only on a genuinely EMPTY database, and that restriction fixes a real
    # production failure.** On a populated database it would create any table the new
    # models define but the schema lacks — at the models' FINAL shape, skipping every
    # migration in between. Alembic's recorded revision stays where it was, so the next
    # `upgrade head` tries to CREATE tables that already exist and dies with "table
    # product_categories already exists". That is exactly what happened on the EC2 box:
    # two deploys failed and rolled back, and the stamp had to be repaired by hand.
    #
    # Restricting it to an empty database removes the divergence entirely: either Alembic
    # built the schema, or there is no schema yet.
    async with engine.begin() as conn:
        existing = await conn.run_sync(
            lambda sync_conn: sa_inspect(sync_conn).get_table_names()
        )
        if not existing:
            await conn.run_sync(Base.metadata.create_all)
            logger.info("Empty database — schema created. Run 'alembic stamp head' next.")
        else:
            logger.info(
                "Database has %d tables; the schema belongs to Alembic "
                "(run 'alembic upgrade head' if a migration is pending)",
                len(existing),
            )
    setup_scheduler()
    try:
        yield
    finally:
        from app.scheduler import scheduler

        # setup_scheduler() returns early when SCHEDULER_ENABLED is false, so the
        # scheduler may never have started. Calling shutdown() on a scheduler
        # that was never started raises AttributeError on its unset event loop —
        # which aborted the whole shutdown path and skipped engine.dispose()
        # below, leaking connections on every exit.
        if scheduler.running:
            try:
                scheduler.shutdown(wait=False)
            except Exception:
                logger.exception("Scheduler shutdown failed")

        await engine.dispose()


# ── The API docs are OFF, and that closed a real hole ────────────────────────────
#
# Asked for as "when someone is not logged in and opens any page or link, it should go to the
# login page". Every page and all ~110 API routes already did — measured by probing each one
# signed out — with **four exceptions FastAPI mounts by default and nothing here had gated**:
# `/docs`, `/redoc`, `/docs/oauth2-redirect` and `/openapi.json`.
#
# `/openapi.json` was the one that mattered: it returned 200 to anyone and enumerated **109 route
# paths** with their parameters, request bodies and full docstrings — including `/ads/apply`, the
# only route in this app that spends money, complete with the prose explaining its guardrails.
# That is a map of the attack surface handed out at the front door, and `/docs` rendered it as a
# form you could click Execute in.
#
# `None` REMOVES the routes rather than protecting them, and removing is the right call over
# gating: a docs page needs no auth if it does not exist, and there is no way to
# accidentally re-open it later by loosening a dependency. This app has two users and no external
# API consumers, so the schema has no audience. `/health` stays public deliberately — it is what
# `deploy/update-ec2.sh` checks over HTTP after a restart, and it returns one word.
app = FastAPI(
    title="Amazon Tracker v2",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

app.include_router(auth.router)
app.include_router(scrape.router)
app.include_router(products.router)
app.include_router(keywords.router)
app.include_router(ws.router)
app.include_router(invoice.router)
app.include_router(portfolio.router)
app.include_router(repeat.router)
app.include_router(repeat.value_router)
app.include_router(assistant.router)
app.include_router(analytics.router)
app.include_router(ads.router)
app.include_router(ads_coverage.router)
app.include_router(ads_negatives.router)
app.include_router(ads_growth.router)
app.include_router(projections.router)
app.include_router(shipment.router)
app.include_router(admin_users.router)
app.include_router(product_prices.router)
app.include_router(orders.router)


@app.exception_handler(PlanLocked)
async def plan_locked_handler(request: Request, exc: PlanLocked):
    """The 9 am-7 pm plan lock (`app.shipment.lock`): 423 Locked, with the words the page shows."""
    from app.shipment.lock import MESSAGE
    return JSONResponse({"error": MESSAGE, "locked": True}, status_code=423)


@app.exception_handler(RedirectException)
async def auth_redirect_handler(request: Request, exc: RedirectException):
    return RedirectResponse(url="/login", status_code=303)


@app.exception_handler(ForbiddenException)
async def forbidden_handler(request: Request, exc: ForbiddenException):
    """A PAGE goes to the first part of the app this person can use; an API call gets a 403.

    Reported as *"this happens to many users… even after login the main app should be
    shown"* — against a screenshot of this JSON, rendered by the browser as the whole page.
    Measured on production: every 403 in three days was `GET /`, from the `warehouse` and
    `accounts` accounts, neither of which holds Dashboard. `/` is the bookmarked address,
    so the first thing those people saw of the app was a raw error object.

    **Never a redirect to /login.** Bouncing an authenticated user there would look like
    their session had expired, and they would log in and loop. `_landing` is the page login
    itself sends them to, so it is one they can open by construction — and if it somehow
    names the page that refused them, `/no-access` breaks the loop.

    **A page request is a GET that ACCEPTS text/html.** Browser navigation sends that;
    `fetch()` sends `*/*` by default, so the screens' own API calls still get a 403 they can
    read, and a redirect to an HTML page would arrive there as an unparseable 200.

    The message no longer says "Admin only". With per-area permissions that is usually
    the wrong remedy: the accounts user refused the Projections tab does not need to
    become an administrator, they need that one area granted. Naming the wrong fix sends
    them to ask for the wrong thing.
    """
    if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
        async with async_session() as db:
            grant, is_admin = await resolve_grant(request, db)
        destination = _landing(grant, is_admin)
        if destination == request.url.path:
            destination = "/no-access"
        return RedirectResponse(url=destination, status_code=303)
    return JSONResponse(
        {
            "error": "You do not have access to this section. Ask the owner to grant it "
            "from the Users screen."
        },
        status_code=403,
    )


# Page routes. Each passes `active` so templates/nav.html can highlight the
# current tab; the nav lives in that one partial because it used to be
# copy-pasted into every template and drifted (projections.html had no Shipment
# link, so opening Projections made the Shipment tab vanish).
#
# Auth is a dependency rather than an inline check so the rule lives in one place.
#
# Each page is gated on its AREA rather than on a role. That is what lets the owner
# grant the accounts person Invoice without also handing over Projections, which the
# two shared passwords could not express. `require_area` re-reads the grant from the
# database on every request, so revoking access takes effect immediately instead of
# whenever a week-long session cookie expires.
@app.get("/", response_class=HTMLResponse)
async def index(request: Request, grant=Depends(require_area(permissions.DASHBOARD))):
    return templates.TemplateResponse(
        request, "index.html", {"active": "dashboard", "grant": grant}
    )


@app.get("/invoice-page", response_class=HTMLResponse)
async def invoice_page(request: Request, grant=Depends(require_area(permissions.INVOICE))):
    return templates.TemplateResponse(
        request, "invoice.html", {"active": "invoice", "grant": grant}
    )


@app.get("/portfolio-page", response_class=HTMLResponse)
async def portfolio_page(request: Request, grant=Depends(require_area(permissions.PORTFOLIO))):
    return templates.TemplateResponse(
        request, "portfolio.html", {"active": "portfolio", "grant": grant, "pf_tab": "profit"}
    )


@app.get("/portfolio-page/repeat", response_class=HTMLResponse)
async def portfolio_repeat_page(request: Request,
                                grant=Depends(require_area(permissions.PORTFOLIO))):
    return templates.TemplateResponse(
        request, "portfolio_repeat.html",
        {"active": "portfolio", "grant": grant, "pf_tab": "repeat"},
    )


@app.get("/portfolio-page/value", response_class=HTMLResponse)
async def portfolio_value_page(request: Request,
                               grant=Depends(require_area(permissions.PORTFOLIO))):
    return templates.TemplateResponse(
        request, "portfolio_value.html",
        {"active": "portfolio", "grant": grant, "pf_tab": "value"},
    )


@app.get("/portfolio-page/analytics", response_class=HTMLResponse)
async def portfolio_analytics_page(request: Request,
                                   grant=Depends(require_area(permissions.PORTFOLIO))):
    return templates.TemplateResponse(
        request, "portfolio_analytics.html",
        {"active": "portfolio", "grant": grant, "pf_tab": "analytics"},
    )


@app.get("/ads-page", response_class=HTMLResponse)
async def ads_page(request: Request, grant=Depends(require_area(permissions.ADS))):
    from app.ads import logic as ads_logic

    return templates.TemplateResponse(request, "ads.html", {
        "active": "ads", "grant": grant,
        # The match-type vocabulary, sent rather than hardcoded in the template — otherwise adding a
        # match type on the server would silently render "?" on screen while the server knew its name.
        "match_labels": ads_logic.MATCH_LABELS,
        "ads_tab": "optimisation",
    })


@app.get("/ads-page/expansion", response_class=HTMLResponse)
async def ads_expansion_page(request: Request, grant=Depends(require_area(permissions.ADS))):
    """Ads → Expansion: what is missing from the account (SKU coverage now; new keywords and targets
    later). Optimisation (`/ads-page`) tunes what already runs."""
    return templates.TemplateResponse(request, "ads_expansion.html", {
        "active": "ads", "grant": grant, "ads_tab": "expansion",
    })


@app.get("/ads-page/growth", response_class=HTMLResponse)
async def ads_growth_page(request: Request, grant=Depends(require_area(permissions.ADS))):
    """Ads → Keyword growth: relevant keywords and competitor targets for each ad group, judged against
    the product page and added at a bid the owner chooses."""
    return templates.TemplateResponse(request, "ads_growth.html", {
        "active": "ads", "grant": grant, "ads_tab": "growth",
    })


@app.get("/portfolio-page/projections", response_class=HTMLResponse)
async def portfolio_projections_page(
    request: Request, grant=Depends(require_area(permissions.PROJECTIONS))
):
    """Projections, a Portfolio sub-tab since 12 Oct 2026. Its own area, so the purchase team can be
    granted stock levels without the Profit tab's margins."""
    return templates.TemplateResponse(
        request, "projections.html", {"active": "portfolio", "grant": grant, "pf_tab": "projections"}
    )


@app.get("/projections-page", response_class=HTMLResponse)
async def projections_page(
    request: Request, grant=Depends(require_area(permissions.PROJECTIONS))
):
    """The old address, kept so a bookmark still opens the page."""
    return await portfolio_projections_page(request, grant)


@app.get("/shipment-page", response_class=HTMLResponse)
async def shipment_page(
    request: Request, grant=Depends(require_area(permissions.SHIPMENT))
):
    return templates.TemplateResponse(
        request, "shipment.html", {"active": "shipment", "grant": grant}
    )


@app.get("/orders-page", response_class=HTMLResponse)
async def orders_page(
    request: Request, grant=Depends(require_area(permissions.ORDERS))
):
    """Amazon Easy Ship orders and today's picking sheet.

    An area grant rather than admin-only: the warehouse is who picks against this sheet.
    """
    return templates.TemplateResponse(
        request, "orders.html", {"active": "orders", "grant": grant}
    )


@app.get("/ops-page", response_class=HTMLResponse)
async def ops_page(request: Request, role: str = Depends(require_packing)):
    """The operations employee's only screen: record what was packed today.

    `require_packing`, not `require_ops_or_admin`. The difference was a real bug caught on
    production: `require_ops_or_admin` reads only the cookie, so a named account that had
    been DISABLED still opened this page for up to a week, while every other page cut it
    off immediately.

    `require_packing` re-checks a named account against the database and leaves
    shared-password sessions on the cookie alone — so OPS_PASSWORD still works even if the
    users table is missing, which is why the API routes keep the looser guard.

    `role` is handed to the template so it can show admin-only affordances without a
    second round trip.
    """
    return templates.TemplateResponse(request, "ops.html", {"active": "ops", "role": role})


@app.get("/pricing-page", response_class=HTMLResponse)
async def pricing_page(request: Request, grant=Depends(require_admin_grant)):
    """Purchase rate, HSN and GST per product. Administrators only.

    Admin rather than an area grant: a purchase rate is the cost side of the business, and
    the Accounts preset deliberately withholds purchase costs for the same reason.

    Takes the Grant so nav.html can render its own tab — passing None is what left the
    Users page reachable only by typing the URL.
    """
    return templates.TemplateResponse(
        request, "pricing.html", {"active": "pricing", "grant": grant}
    )


@app.get("/users-page", response_class=HTMLResponse)
async def users_page(request: Request, grant=Depends(require_admin_grant)):
    """Create logins and decide what each person may see. Administrators only.

    Takes the Grant rather than just the username so nav.html can render its own tab —
    passing None left this page as the one screen with no Users link, reachable only by
    typing the URL.
    """
    return templates.TemplateResponse(
        request, "users.html", {"active": "users", "grant": grant}
    )


@app.get("/no-access", response_class=HTMLResponse)
async def no_access(request: Request):
    """Where a signed-in user with no areas at all lands.

    Reachable only if the owner created an account and granted nothing. A 403 loop or a
    redirect to /login would look like a broken account; this says what happened and who
    to ask.
    """
    return templates.TemplateResponse(request, "no_access.html", {"active": ""})


@app.get("/health")
async def health():
    return {"status": "ok"}
