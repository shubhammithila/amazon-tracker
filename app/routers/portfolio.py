"""The Portfolio tab: which products earn their place, and which to churn.

Replaced a CSV upload. The previous version asked the owner to download a Business Report from
Seller Central and upload it, then wrote the aggregate to a JSON file at repo root — so the
analysis was stale the moment it was saved, could not be repeated without a human, and lived
outside the database like the shipment plan used to.

**Nothing here calls Amazon.** Every route reads stored rows, because a Data Kiosk query takes
one to two minutes and a page that called it would hang. ``POST /refresh`` starts the background
job and returns immediately; the screen polls ``/refresh-status``.

**Nothing here writes to Amazon, and no verdict is ever applied.** The tab reads economics, reads
our own review scraper, and records the owner's own decision. Turning ads off or delisting a
product stays a human action in Seller Central: a dashboard that could kill a SKU on a threshold
is a dashboard that kills a SKU on a bad data day.
"""
import io
import logging
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import permissions, users as users_repo
from app.database import get_db
from app.portfolio import channel_store, columns, economics, export, logic, merges, refresh, repository
from app.portfolio import channels as channels_mod
from app.routers.auth import get_current_username, require_area
from app.shipment import catalogue, documents
# The category classification lives on the SHIPMENT side, keyed on the product name. Imported
# rather than duplicated: the owner classifies a product once and both tabs must agree, and
# `shipment.logic`'s keyword ORDER is the rule ("Bangla Chana Sattu" is a sattu, not a chana).
from app.shipment import repository as ship_repository

router = APIRouter(prefix="/portfolio")
logger = logging.getLogger(__name__)

#: Ratings older than this are called out on screen. Three days, because the scrape is daily by
#: design — anything older means it has been failing, and a stale star rating silently averaged
#: into a kill decision is exactly what should be visible instead. They were NINE days old when
#: this was written.
STALE_RATING_DAYS = 3


#: The finished Profit payload, per (window, include_inactive), for one data version.
#:
#: **Measured on production: 1.0 / 1.6 / 2.2 s for 7 / 30 / 60 days, on every click**, of which the
#: arithmetic was 0.04 s — the rest was reading the same stored rows again (and the MRP sheet). The
#: answer only changes when its inputs do, so it is kept until `_data_version` moves, and for at most
#: the MRP sheet's contents (`catalogue.content_stamp`), so an edited Active flag drops it too. The
#: time limit is only a safety belt. A deep copy is handed out, because callers decorate the result
#: (`_attach_stock`) or filter it (the export). At most `DASHBOARD_CACHE_ENTRIES` windows are kept,
#: so custom ranges cannot grow it without bound on a 951 MB box. `portfolio.warm` keeps the
#: presets built, so the first click after a refresh is quick too.
DASHBOARD_CACHE_SECONDS = 6 * 3600
DASHBOARD_CACHE_ENTRIES = 12
_DASH_CACHE: dict = {}


async def _data_version(db: AsyncSession) -> tuple:
    """Everything the Profit figures are computed from that can change: the stored days (and SB
    attribution, which arrives with an Ads refresh), the owner's decisions, thresholds and
    categories, and the ratings scrape. One cheap MAX/COUNT each."""
    from sqlalchemy import func, select

    from app.models import (
        AdsDaily, AdsRefresh, ChannelSalesDaily, EconomicsDaily, PortfolioSettings, ProductCategory,
        ProductDecision, RatingHistory,
    )

    async def one(query):
        return (await db.execute(query)).one()

    return (
        tuple(await one(select(func.max(EconomicsDaily.fetched_at)))),
        tuple(await one(select(func.max(AdsDaily.fetched_at)))),
        tuple(await one(select(func.max(AdsRefresh.id)))),
        tuple(await one(select(func.count(ProductDecision.id), func.max(ProductDecision.decided_at)))),
        tuple(await one(select(func.max(PortfolioSettings.updated_at)))),
        tuple(await one(select(func.count(ProductCategory.id), func.max(ProductCategory.updated_at)))),
        tuple(await one(select(func.max(RatingHistory.id)))),
        tuple(await one(select(func.count(ChannelSalesDaily.id), func.max(ChannelSalesDaily.synced_at)))),
    )


def clear_dashboard_cache() -> None:
    _DASH_CACHE.clear()


async def _dashboard(
    db: AsyncSession,
    window: tuple[str, str] | None = None,
    *,
    include_inactive: bool = False,
) -> dict:
    """`_build_dashboard`, cached per data version. See `_DASH_CACHE`."""
    import copy
    import time

    window = window or await repository.latest_window(db)
    version = (date.today(), await _data_version(db), await catalogue.content_stamp())
    if _DASH_CACHE.get("version") != version:
        _DASH_CACHE.clear()
        _DASH_CACHE["version"] = version
    key = (tuple(window) if window else None, bool(include_inactive))
    hit = _DASH_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < DASHBOARD_CACHE_SECONDS:
        return copy.deepcopy(hit[1])
    data = await _build_dashboard(db, window, include_inactive=include_inactive)
    entries = [k for k in _DASH_CACHE if k != "version"]
    if len(entries) >= DASHBOARD_CACHE_ENTRIES:
        _DASH_CACHE.pop(min(entries, key=lambda k: _DASH_CACHE[k][0]))
    _DASH_CACHE[key] = (time.monotonic(), copy.deepcopy(data))
    return data


async def _build_dashboard(
    db: AsyncSession,
    window: tuple[str, str] | None = None,
    *,
    include_inactive: bool = False,
) -> dict:
    """The portfolio, its verdicts and its provenance. ONE function behind screen and export.

    Reads local rows only. The catalogue is loaded live (with its own cache fallback) because it
    decides which products exist, what they are called, what each pack weighs, and — since the
    Active flag — **which of them still count**. The stale
    ``app/invoice/product_families.json`` the old tab read had 205 ASINs against the sheet's 271.

    Five sources, each answering something the others cannot: the economics (margins), the ads
    report (ACOS), the per-SKU economics (the merchant/FBA split), our review scraper (ratings)
    and the owner's own decisions. All optional except the economics — without ads credentials the
    tab shows exactly what it showed before ACOS existed.
    """
    window = window or await repository.latest_window(db)

    # **An INCOMPLETE range returns nothing rather than a short sum**, and that refusal is the
    # point of storing days at all. Found by driving the real screen: a 90-day range over 40 stored
    # days rendered 2 products and a total, labelled "90 days" — a figure 50 days short, on a
    # dashboard whose entire purpose is deciding which products to stop selling. The banner said
    # which days were missing while the grid quietly showed a plausible wrong number beside it.
    #
    # The same rule `POST /ads/preview` follows for a bid rule: a partial window is refused, not
    # summed. `completeness` travels regardless, so the screen names the missing days and offers the
    # fetch — an empty grid WITH a reason, rather than a filled one with a caveat.
    completeness = (
        await repository.range_completeness(db, window[0], window[1]) if window else None
    )
    summable = bool(completeness and completeness["complete"])

    econ_rows = await repository.load_snapshot(db, window) if summable else []
    sku_rows = await repository.load_sku_snapshot(db, window) if summable else []
    ads_by_asin, ads_by_sku = (
        await repository.load_ads_snapshot(db, window) if summable else ({}, {})
    )
    sheet_catalogue, catalogue_warning, source = await catalogue.load_catalogue()
    ratings = await repository.load_ratings(db)
    decisions = await repository.load_decisions(db)
    thresholds = await repository.load_settings(db)

    result = logic.portfolio(
        econ_rows, sheet_catalogue, ratings, decisions, date.today(),
        ads_by_asin=ads_by_asin,
        channels=logic.channel_split(sku_rows, ads_by_sku),
        thresholds=thresholds,
        include_inactive=include_inactive,
        flavour_keys=await repository.flavour_keys(db, sheet_catalogue),
        merges=await merges.load(db),
        other_channels=await channel_store.load(db, window) if summable else {},
    )
    # Flipkart and website rows are pushed by the server sync job each morning: the screen says how far they reach.
    result["channel_coverage"] = await channel_store.coverage(db)
    result["channel_labels"] = dict(channels_mod.LABELS)
    result["catalogue_source"] = source
    result["catalogue_warning"] = catalogue_warning
    result["last_refresh"] = await repository.last_refresh(db)
    result["window"] = window
    # **ONE computation of "can this range be answered", and the SERVER owns it.**
    #
    # This used to be `windows_available` — the exact windows previously fetched — and the screen
    # compared the requested range against that list to decide whether to show an instant dot or a
    # "Fetch (~12 min)" button. That is one rule computed twice, which is the defect this codebase
    # has shipped three times (the Orders tab's "86 orders beside 87 lines"; the Ads tab's
    # `insideDailyCoverage`, where a merged span promised "summed instantly" for windows the server
    # then refused). So the answer now comes from `range_completeness` alone, per requested range.
    #
    # `coverage` travels too, but for PROSE only — a span cannot see an interior gap, which is
    # exactly how the Ads tab's version came to lie.
    result["completeness"] = completeness
    result["coverage"] = await repository.coverage(db)
    result["ratings_as_of"], result["ratings_stale"] = _rating_freshness(ratings)
    # Whether ACOS is available at all, so the screen can say "not configured" rather than
    # rendering a column of dashes with no explanation.
    result["acos_available"] = bool(ads_by_asin)
    result["verdict_help"] = {
        verdict: text.format(**thresholds)
        for verdict, text in logic.VERDICT_HELP.items()
    }
    result["verdict_order"] = list(logic.VERDICT_ORDER)
    # Sent from here so a phase renamed in `refresh` cannot render as a raw key on screen — the
    # template has no list of its own to fall out of step.
    result["phase_labels"] = dict(refresh.PHASE_LABELS)

    # ── The three groups, and the category strip ──
    #
    # Both are VIEWS over `result`, computed HERE rather than in the template. A figure computed in
    # the browser drifts from the one the server believes, and this codebase has shipped that three
    # times: the Orders tab's "86 orders beside 87 lines", the Portfolio parent rows that exist to
    # prevent it, and the ads campaign headers rolled up in `logic.group_changes`.
    #
    # The six verdicts are untouched. The mapping travels so the screen cannot hold a second copy
    # that falls out of step — the same reason `phase_labels` and `MATCH_LABELS` are sent.
    result["group_order"] = list(logic.GROUP_ORDER)
    result["verdict_groups"] = dict(logic.VERDICT_GROUPS)
    result["group_flags"] = dict(logic.GROUP_FLAGS)
    # Which decision each editable threshold serves, so the rules panel can group its inputs under
    # Scale / Kill. Sent from here as well as from GET /settings because the panel renders inline
    # from the dashboard payload, and two sources for one mapping is the defect this list avoids.
    result["threshold_groups"] = dict(logic.THRESHOLD_GROUPS)
    result["group_counts"] = logic.group_counts(result["parents"])
    result["sku_group_counts"] = logic.group_counts(result["skus"])

    # Categories come from the SHIPMENT tab's own table, keyed on the casefolded product name.
    # Reusing that classification rather than inventing a second one is the point: the owner
    # classifies a product once, and the packer's sort order and this strip then agree.
    category_rows = await ship_repository.load_categories(db)
    result["category_totals"] = logic.category_totals(
        result["parents"],
        {row.product_key: row.priority for row in category_rows},
    )
    return result


async def _attach_stock(db: AsyncSession, data: dict) -> None:
    """Put the Projections tab's "Total stock to hold" on each product row, by the same row id.

    Kept OUT of `_dashboard`, which the Projections tab itself builds on. A failure here must not
    take the Profit tab down with it, so the column reads as dashes instead.
    """
    from app.projections import service as projections

    try:
        stock = await projections.stock_by_key(db)
    except Exception:  # noqa: BLE001
        logger.exception("stock to hold could not be computed for the Profit tab")
        stock = {}
    for parent in data.get("parents") or []:
        entry = stock.get(parent.get("parent_asin")) or {}
        parent["total_stock"] = entry.get("total_stock")
        parent["to_purchase"] = entry.get("to_purchase")


def _rating_freshness(ratings: dict) -> tuple[str | None, bool]:
    """The newest rating timestamp, and whether it is too old to trust silently.

    Stated rather than assumed: the review scrape is what makes a rating-based verdict
    meaningful, and it is the one input to this dashboard that can quietly stop running.
    """
    stamps = [row.get("scraped_at") for row in ratings.values() if row.get("scraped_at")]
    if not stamps:
        return None, True
    newest = max(stamps)
    try:
        age = datetime.utcnow() - datetime.fromisoformat(newest)
    except (TypeError, ValueError):
        return newest, True
    return newest, age > timedelta(days=STALE_RATING_DAYS)


def _requested_window(start: str | None, end: str | None, days: int | None):
    """Turn query parameters into a window, or return an error message for a 400.

    Returns ``(window, error)``: exactly one is None. Validated here rather than deep in the
    fetch so a bad range is refused before any work, and the message reaches the screen verbatim.
    """
    if start and end:
        try:
            return economics.validate_window(start, end), None
        except ValueError as exc:
            return None, str(exc)
    if days:
        try:
            span = int(days)
        except (TypeError, ValueError):
            return None, "days must be a whole number."
        if span < 1 or span > economics.MAX_WINDOW_DAYS:
            return None, f"days must be between 1 and {economics.MAX_WINDOW_DAYS}."
        return economics.window_for(date.today(), span), None
    return None, None            # neither given: use whatever is stored


async def _column_payload(request: Request, db: AsyncSession) -> dict:
    """The column vocabulary, this person's normalised layout, and WHERE it is saved.

    `"account"` for a named login, `"browser"` for a shared-password session — which has no user
    row to save against, so the page keeps its layout in localStorage instead. Normalised on READ
    as well as write, so a stored value that went bad can never break the table.
    """
    username = get_current_username(request)
    saved = (await users_repo.load_preference(db, username, columns.PREFERENCE_KEY)
             if username else None)
    return {
        "columns": columns.COLUMNS,
        "column_layout": columns.normalise_column_layout(
            saved if saved is not None else columns.DEFAULT_LAYOUT
        ),
        "column_scope": "account" if username else "browser",
    }


@router.get("")
async def get_portfolio(
    request: Request,
    start: str | None = None,
    end: str | None = None,
    days: int | None = None,
    include_inactive: bool = False,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.PORTFOLIO)),
):
    """The whole dashboard. Local rows only — no Amazon call.

    ``?days=30`` or ``?start=&end=`` selects a range; both are validated to at most 90 days and
    to end no later than yesterday. **Any range inside the stored coverage is answered instantly**,
    because the cache is keyed per DAY and a window is a sum over days — it no longer has to have
    been fetched as that exact window. A range with a missing day still returns empty rather than
    fetching, because a fetch takes ~15 minutes and a GET must not block on one.

    ``?include_inactive=1`` brings back the products marked ``Active = N`` in the MRP sheet. **A
    parameter rather than a browser-side filter**, so the screen never holds a second copy of the
    rule — the deletion `windows_available` earned. The flag is echoed in the payload, so the toggle
    renders from the server's answer rather than from what the browser believes it asked for.

    Carries ``last_refresh``, ``ratings_as_of``, ``completeness`` and ``coverage`` so the screen can
    say how old these numbers are and, when a range cannot be answered, WHICH days are missing —
    the things the CSV upload could never tell anyone.
    """
    window, error = _requested_window(start, end, days)
    if error:
        return JSONResponse({"error": error}, status_code=400)

    data = await _dashboard(db, window, include_inactive=include_inactive)
    await _attach_stock(db, data)
    return JSONResponse({
        **data,
        **(await _column_payload(request, db)),
        "refresh": refresh.status(),
        "window_days": economics.WINDOW_DAYS,
        "max_window_days": economics.MAX_WINDOW_DAYS,
        # Every margin here is Amazon's net proceeds, which excludes what it costs to MAKE the
        # product. Flagged in the payload rather than only in the template, so an export cannot
        # present the number without the caveat.
        "pre_cogs": True,
    })


@router.put("/column-prefs")
async def put_column_prefs(
    request: Request,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.PORTFOLIO)),
):
    """Save the caller's column layout. `{"order": [...], "hidden": [...]}`.

    **The account is the SESSION's, never the body's** — a `username` in the body is ignored, so a
    person can only ever write their own layout. Normalised before storing, so what is saved is
    exactly what will be read back.

    A shared-password session has no row to save against: 409 rather than a silent no-op, so a
    client that forgot `column_scope` is a visible bug rather than a layout that never sticks.
    """
    username = get_current_username(request)
    if not username:
        return JSONResponse(
            {"error": "Shared-password sessions keep their column layout in this browser."},
            status_code=409,
        )
    try:
        body = await request.json()
    except Exception:                       # noqa: BLE001 - a malformed body is a 400
        return JSONResponse({"error": "Expected a JSON body."}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "Expected a JSON object."}, status_code=400)

    layout = columns.normalise_column_layout(
        {"order": body.get("order"), "hidden": body.get("hidden", [])}
    )
    if not await users_repo.save_preference(db, username, columns.PREFERENCE_KEY, layout):
        return JSONResponse({"error": "Your account was not found."}, status_code=404)
    return JSONResponse({"column_layout": layout})


@router.post("/refresh")
async def start_refresh(
    request: Request,
    start: str | None = None,
    end: str | None = None,
    days: int | None = None,
    grant=Depends(require_area(permissions.PORTFOLIO)),
):
    """Start the refresh and return at once. Optionally for a specific window.

    **Does not await the job.** The economics query takes ~30 seconds and the ad report ~12
    minutes, so awaiting would hold the request open and time out behind Caddy.

    A second call while one runs is refused by ``refresh.run`` itself rather than by a check
    here — the guard belongs with the state it protects, so every caller inherits it. The 409 is
    still returned early so the screen gets an immediate answer instead of a started-then-refused
    task.
    """
    import asyncio

    if refresh.status().get("running"):
        return JSONResponse(
            {"error": "A refresh is already running.", "refresh": refresh.status()},
            status_code=409,
        )

    window, error = _requested_window(start, end, days)
    if error:
        return JSONResponse({"error": error}, status_code=400)

    # Fire and forget. The task holds its own session: the request's session closes when this
    # handler returns, so using it would fail once the response was sent.
    # Economics for the whole window; the ad report only for the days `ads_daily` is missing — see
    # `refresh.plan_manual` for the outage a whole-window ad report caused.
    from app import ist
    from app.portfolio import economics as economics_api

    if not window:
        window = economics_api.window_for(ist.today(), economics_api.WINDOW_DAYS)
    plan = await refresh.plan_manual(window[0], window[1])
    asyncio.create_task(refresh.run(**plan))
    return JSONResponse({"started": True, "refresh": refresh.status()})


@router.get("/settings")
async def get_settings_route(
    request: Request,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.PORTFOLIO)),
):
    """The effective verdict thresholds, plus the defaults and each rule in words.

    `defaults` travels alongside so the panel can offer a Reset without hardcoding the measured
    values in the template — one source of truth for numbers that are evidence.
    """
    thresholds = await repository.load_settings(db)
    return JSONResponse({
        "thresholds": thresholds,
        "defaults": logic.DEFAULT_THRESHOLDS,
        "help": {
            verdict: text.format(**thresholds)
            for verdict, text in logic.VERDICT_HELP.items()
        },
        "verdict_order": list(logic.VERDICT_ORDER),
        # Which decision each threshold serves, so the panel groups its inputs under Scale / Kill
        # without holding a copy of that mapping. `group_order` travels too, so the headings run in
        # the same order as the tabs.
        "threshold_groups": dict(logic.THRESHOLD_GROUPS),
        "group_order": list(logic.GROUP_ORDER),
    })


@router.post("/settings")
async def save_settings_route(
    request: Request,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.PORTFOLIO)),
):
    """Save edited thresholds. `{"thresholds": {...}}`, or `{}` to reset to the measured defaults.

    **An unknown key is a 400, not a silent no-op.** A typo that appeared to save and changed
    nothing would be worse than an error: the owner would believe a rule had moved when it had
    not, and act on verdicts computed the old way.

    Verdicts recompute from stored rows on the next load, so no Amazon call is needed — changing a
    threshold is instant.
    """
    try:
        body = await request.json()
    except Exception:                       # noqa: BLE001 - a malformed body is a 400
        return JSONResponse({"error": "Expected a JSON body."}, status_code=400)

    values = (body or {}).get("thresholds")
    if values is None:
        values = {}
    if not isinstance(values, dict):
        return JSONResponse(
            {"error": "thresholds must be an object of {name: number}."}, status_code=400
        )

    unknown = sorted(set(values) - set(logic.DEFAULT_THRESHOLDS))
    if unknown:
        return JSONResponse(
            {"error": f"Unknown threshold(s): {', '.join(unknown)}. "
                      f"Valid names: {', '.join(sorted(logic.DEFAULT_THRESHOLDS))}."},
            status_code=400,
        )
    # **Range-checked, not merely parseable.** `good_rating: 99` and `kill_tacos: -1` both used to
    # store cleanly, and both silently broke a rule: the first zeroed BEST BET (nothing is rated 99
    # stars) and the second made the help text read "TACOS above -100%". Found by /qa. The check
    # lives in `logic` so the same bounds apply when reading a row back.
    for key, value in values.items():
        error = logic.threshold_error(key, value)
        if error:
            return JSONResponse({"error": error}, status_code=400)

    thresholds = await repository.save_settings(
        db, values, updated_by=getattr(grant, "username", "") or ""
    )
    logger.info("portfolio: thresholds saved (%d edited)", len(values))
    return JSONResponse({
        "status": "saved",
        "thresholds": thresholds,
        "help": {
            verdict: text.format(**thresholds)
            for verdict, text in logic.VERDICT_HELP.items()
        },
    })


@router.get("/refresh-status")
async def refresh_status(
    request: Request,
    grant=Depends(require_area(permissions.PORTFOLIO)),
):
    """Live progress for the banner. Cheap enough to poll every few seconds."""
    return JSONResponse(refresh.status())


@router.post("/decision")
async def save_decision(
    request: Request,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.PORTFOLIO)),
):
    """Record a decision about one product. ``{"parent_asin", "decision", "note"}``.

    ``decision`` is one of kill / keep / watch, or empty to clear it. Validated against the
    tuple so a typo cannot create a fourth category the dashboard can neither filter nor count.

    **The figures at this moment are stored with it.** Revisiting a kill in three months
    otherwise means trusting memory about what the margin was, and being able to check whether a
    decision worked is the whole reason these are kept rather than a name in a set — which is all
    the ``discontinued_products.json`` this replaces ever held.

    Writes nothing to Amazon. This is a note to ourselves.
    """
    try:
        body = await request.json()
    except Exception:                       # noqa: BLE001 - a malformed body is a 400
        return JSONResponse({"error": "Expected a JSON body."}, status_code=400)

    parent_asin = str((body or {}).get("parent_asin") or "").strip().upper()
    decision = str((body or {}).get("decision") or "").strip().lower()
    note = str((body or {}).get("note") or "").strip()

    if not parent_asin:
        return JSONResponse({"error": "parent_asin is required."}, status_code=400)
    if decision and decision not in repository.DECISIONS:
        return JSONResponse(
            {"error": f"decision must be one of {', '.join(repository.DECISIONS)}, or empty."},
            status_code=400,
        )

    # The numbers as they stand right now, so the decision can be judged later against what was
    # actually on screen when it was taken.
    #
    # **`include_inactive=True`, and that is not a detail.** The parent is looked up by
    # `parent_asin` in `data["parents"]`, so on the default view a decision about a product hidden
    # by the Active flag would find nothing, leave `snapshot` as None, and store a decision with no
    # figures — silently defeating the one thing `ProductDecision.snapshot_json` exists for. The
    # products most likely to be marked KILL are exactly the ones the sheet has already retired.
    snapshot = None
    if decision:
        data = await _dashboard(db, include_inactive=True)
        parent = next(
            (p for p in data["parents"] if p["parent_asin"] == parent_asin), None
        )
        if parent:
            snapshot = {
                "verdict": parent["verdict"],
                "sales": parent["sales"],
                "ad_spend": parent["ad_spend"],
                "net": parent["net"],
                "net_pct": parent["net_pct"],
                "tacos": parent["tacos"],
                # ACOS travels with the decision too: "I killed this at 285% ACOS" is a more
                # specific claim than the margin alone, and it is the one that justifies
                # cutting ad spend rather than the product.
                "acos": parent.get("acos"),
                "units": parent["units"],
                "rating": parent["rating"],
                "window": data.get("window"),
            }

    decisions = await repository.save_decision(
        db, parent_asin, decision,
        note=note, snapshot=snapshot,
        decided_by=getattr(grant, "username", "") or "",
    )
    logger.info(
        "portfolio: decision %r recorded for %s", decision or "(cleared)", parent_asin
    )
    return JSONResponse({"status": "saved", "decisions": decisions})


@router.get("/download.xlsx")
async def download_portfolio(
    request: Request,
    start: str | None = None,
    end: str | None = None,
    days: int | None = None,
    include_inactive: bool = False,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.PORTFOLIO)),
):
    """EVERY product and every column, in the same format as the filtered export.

    The screen's buttons use `POST /portfolio/export`, which downloads exactly the rows on screen;
    this stays as the way to get everything. Built through `_dashboard`, so the file and the screen
    cannot disagree about a figure.
    """
    window, error = _requested_window(start, end, days)
    if error:
        return JSONResponse({"error": error}, status_code=400)
    data = await _dashboard(db, window, include_inactive=include_inactive)
    table = export.build_table(data)
    return StreamingResponse(
        export.build_xlsx(table),
        media_type=XLSX_TYPE,
        headers={"Content-Disposition":
                 f'attachment; filename="{export.filename(data.get("window"), "", "xlsx")}"'},
    )


XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
#: A hand-built request is not a trust boundary: bound what it may ask for.
MAX_EXPORT_IDS = 5000


@router.post("/export")
async def export_portfolio(
    request: Request,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.PORTFOLIO)),
):
    """Exactly the rows on screen, as Excel or PDF.

    The browser sends WHICH rows (`ids`, as its own `visible()` returned them, in screen order),
    which are expanded (`open`), which columns in what order (`columns`), the grain (`view`) and the
    window; the figures are rebuilt here from `_dashboard`. So every filter the screen has — the
    category card, the group tab, custom filters, search — is honoured without a second copy of it,
    and no number comes from the client.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Send a JSON body."}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "Send a JSON object."}, status_code=400)
    fmt = body.get("format")
    if fmt not in ("xlsx", "pdf"):
        return JSONResponse({"error": "format must be xlsx or pdf."}, status_code=400)
    view = "skus" if body.get("view") == "skus" else "products"

    def strings(key):
        value = body.get(key)
        if value is None:
            return None
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError(key)
        return value[:MAX_EXPORT_IDS]

    try:
        ids, opened, columns = strings("ids"), strings("open") or [], strings("columns")
    except ValueError as exc:
        return JSONResponse({"error": f"{exc} must be a list of strings."}, status_code=400)
    if ids is None:
        return JSONResponse({"error": "ids is required — the rows to export."}, status_code=400)

    window, error = _requested_window(body.get("start"), body.get("end"), None)
    if error:
        return JSONResponse({"error": error}, status_code=400)
    data = await _dashboard(db, window, include_inactive=bool(body.get("include_inactive")))
    await _attach_stock(db, data)
    table = export.build_table(data, view=view, ids=ids, open_ids=opened, columns=columns)

    label = str(body.get("label") or "")[:120]
    span = data.get("window")
    name = export.filename(span, label, fmt)
    if fmt == "xlsx":
        stream, media = export.build_xlsx(table), XLSX_TYPE
    else:
        title = "Portfolio" + (f" · {span[0]} to {span[1]} (IST)" if span else "")             + (f" · {label}" if label else "")
        stream, media = export.build_pdf(table, title), "application/pdf"
    return StreamingResponse(stream, media_type=media,
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/channels/import")
async def import_channel_sales(request: Request, db: AsyncSession = Depends(get_db)):
    """The server sync job's daily push of Flipkart and website sales (`channel_sync.py`). Token, not login.

    Off (404) until CHANNEL_IMPORT_TOKEN is set, so a deployment that never configured it exposes
    nothing. Each (channel, day) in the body replaces what was stored for it.
    """
    import hmac

    from fastapi import HTTPException

    from app.portfolio import channel_store

    from app.config import get_settings

    expected = get_settings().channel_import_token
    if not expected:
        raise HTTPException(status_code=404)
    given = request.headers.get("x-channel-token") or ""
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="bad or missing X-Channel-Token")
    body = await request.json()
    try:
        rows = channel_store.validate((body or {}).get("rows") or [])
    except channel_store.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    result = await channel_store.replace(db, rows)
    clear_dashboard_cache()
    return result
