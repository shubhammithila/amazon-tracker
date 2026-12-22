import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select, delete

from app import ist
from app.config import get_settings
from app.database import async_session
from app.models import (
    Product, Keyword, KeywordRanking,
    PriceHistory, BSRHistory, RatingHistory, SellerOffer,
)
from app.orders import spapi_orders
from app.scraper.engine import run_scrape, scrape_state, ScrapeAlreadyRunning
from app.scraper.keyword_tracker import track_keyword_rankings
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)
settings = get_settings()

scheduler = AsyncIOScheduler()

#: How often to pull Amazon orders. Asked for: "every 30 mins is fine + manual refresh
#: button". At 3 pages a run that is 3.8% of the getOrders rate budget, leaving ample room
#: for the manual button and for the 90-day backfill.
ORDER_REFRESH_MINUTES = 30

#: The routine refresh looks back to MIDNIGHT IST, not a number of days.
#:
#: **This has now been wrong in both directions, and the measurements are why.** It was 14 days
#: while the fetch was bounded by order status, which buried today's work under pages of
#: `Delivered`. It then became 90 days once `EasyShipShipmentStatuses` bounded the answer — safe
#: at the time, because `PendingSchedule,PendingPickUp` has almost no history.
#:
#: Adding `PickedUp` to that filter (without which 99 of the day's 194 orders were never
#: fetched at all) reversed the trade-off again: `PickedUp` has MONTHS of history, and
#: `getOrders` pages oldest-first. Measured on 2026-08-26 with the 90-day window: 800 rows
#: across 8 pages, about three minutes, and **0** of them due today.
#:
#: Midnight IST puts today's orders on page 1 — 193 of them, matching Seller Central — because
#: an order dispatched today was necessarily updated today. The deeper catch-up is the manual
#: button's job.
ORDER_REFRESH_DAYS = spapi_orders.TODAY_ONLY

#: Pages per pass. **The old value of 4 was derived from the wrong quantity and truncated every
#: run**, which put a warning on the dispatch screen saying orders were missing from today's
#: sheet.
#:
#: The reasoning it replaced was "a day's dispatch is ~200 orders = 2 pages, so 4 is double".
#: That measures the wrong set. `LastUpdatedAfter=midnight IST` does not mean "orders FOR today";
#: it means every order Amazon TOUCHED today — and Amazon touches an order on every status
#: move, so yesterday's 188 and Sunday's 264 are all in the answer as they walk
#: `PendingPickUp → PickedUp → OutForDelivery → Delivered`. Measured on 2026-08-27: 1,790 rows
#: match the status filter and ~600 are updated on a busy day.
#:
#: 12 pages = 1,200 orders, so the pass reaches its natural end and the warning stops firing.
#: The cost is affordable because it is a CEILING, not the usual spend: a typical run stops at
#: ~6 pages (~2.2 min) when Amazon returns no NextToken. Worst case is 12 × 22.5s = 4.5 minutes,
#: comfortably inside the 30-minute interval, and 48 runs × 12 pages is 576 of the 3,840 daily
#: getOrders calls — 15% of the budget.
#:
#: Reaching the cap is still reported rather than silently truncating; see
#: `spapi_orders.fetch_easy_ship_orders` for why that message must not claim today's sheet is
#: incomplete.
ORDER_REFRESH_PAGES = 12


async def scheduled_product_scrape():
    # Cheap pre-check so we don't load every ASIN for nothing. run_scrape()
    # performs the authoritative atomic claim and raises ScrapeAlreadyRunning
    # if a manual run wins the race, so this is an optimisation, not the guard.
    if scrape_state.running:
        logger.info("Scrape already running, skipping scheduled run")
        return

    async with async_session() as db:
        products = (await db.execute(
            select(Product).where(Product.is_active == True)
        )).scalars().all()
        asins = [p.asin for p in products]

    if not asins:
        logger.info("No active products to scrape")
        return

    logger.info(f"Starting scheduled scrape of {len(asins)} products")

    # Save each result immediately as it comes in (don't buffer all 250+ in memory)
    async def on_result(result):
        if result.get("status") == "OK":
            try:
                from app.routers.scrape import save_results_to_db
                async with async_session() as db:
                    await save_results_to_db([result], db)
            except Exception as e:
                logger.warning(f"Failed to save result for {result.get('asin')}: {e}")

    async def on_complete(results):
        logger.info(f"Scheduled scrape complete: {len(results)} results")

    try:
        await run_scrape(asins, on_result=on_result, on_complete=on_complete)
    except ScrapeAlreadyRunning:
        # A manual scrape claimed the scraper between the pre-check and here.
        # Never touch scrape_state — those results belong to the other run.
        logger.info("Scheduled scrape skipped: a manual scrape started first")
        return

    # Free the buffered results now that every row is persisted. Safe here
    # because the atomic claim guarantees this run owned the state; the previous
    # unconditional clears could wipe a concurrent manual scrape's results.
    scrape_state.results.clear()


async def scheduled_keyword_track():
    async with async_session() as db:
        keywords = (await db.execute(
            select(Keyword).where(Keyword.is_active == True)
        )).scalars().all()

        products = (await db.execute(
            select(Product).where(Product.is_active == True)
        )).scalars().all()

        if not keywords or not products:
            return

        target_asins = {p.asin for p in products}
        asin_to_id = {p.asin: p.id for p in products}
        now = datetime.utcnow()

        for kw in keywords:
            try:
                rankings = await track_keyword_rankings(kw.keyword, target_asins)
                for r in rankings:
                    product_id = asin_to_id.get(r["asin"])
                    if product_id:
                        db.add(KeywordRanking(
                            keyword_id=kw.id,
                            product_id=product_id,
                            rank_position=r["rank_position"],
                            page_number=r["page_number"],
                            is_sponsored=r["is_sponsored"],
                            scraped_at=now,
                        ))
            except Exception as e:
                logger.error(f"Keyword tracking failed for '{kw.keyword}': {e}")

        await db.commit()
    logger.info("Scheduled keyword tracking complete")


async def scheduled_purge_old_history():
    """Delete history rows older than settings.data_retention_days.

    The setting existed but nothing ever read it, so price/BSR/rating/seller
    history grew without bound. At ~250 ASINs scraped daily that is ~91k rows a
    year per table on a t2.micro with a 90-day retention policy on paper.
    """
    days = settings.data_retention_days
    if not days or days <= 0:
        logger.info("Data retention disabled (data_retention_days <= 0)")
        return

    cutoff = datetime.utcnow() - timedelta(days=days)
    deleted_total = 0

    async with async_session() as db:
        for model in (PriceHistory, BSRHistory, RatingHistory, SellerOffer, KeywordRanking):
            result = await db.execute(
                delete(model).where(model.scraped_at < cutoff)
            )
            count = result.rowcount or 0
            deleted_total += count
            if count:
                logger.info(f"Retention: deleted {count} rows from {model.__tablename__}")
        await db.commit()

    # Amazon orders are purged separately, because they have no `scraped_at` — the age of
    # an order is its PURCHASE date. Routed through the repository rather than a DELETE
    # here, so the cascade to amazon_order_items goes through the ORM and this file does
    # not become a second place that knows how order rows are shaped.
    from app.orders import repository as orders_repo

    async with async_session() as db:
        orders_gone = await orders_repo.purge_older_than(db, days)
    if orders_gone:
        deleted_total += orders_gone
        logger.info(f"Retention: deleted {orders_gone} rows from amazon_orders")

    # The Ads tab's per-day rows, on their OWN retention (30 days, not `data_retention_days`).
    #
    # **Purged here as well as inside the refresh, and that redundancy is the point.** The refresh
    # purges on its success path, so a week of failed ad reports would leave the table unpruned —
    # and this is the fastest-growing table in the app: ~6,500 rows per day, against a disk that
    # has sat at 91%. A retention sweep that only runs when a fetch succeeds is not a retention
    # policy, it is a side effect.
    from app.ads import repository as ads_repo

    async with async_session() as db:
        ads_gone = await ads_repo.purge_daily(db)
    if ads_gone:
        deleted_total += ads_gone
        logger.info(
            f"Retention: deleted {ads_gone} rows from ads_performance_daily "
            f"(kept {ads_repo.DAILY_RETENTION_DAYS} days)"
        )

    # The bid-change LEDGER, kept 12 months rather than 30 days. It is the undo chain, the audit trail
    # for the only feature in this app that spends money, and the source of the true current bid — and
    # unlike the report rows above it cannot be refetched from Amazon, which is why it is kept long.
    # Bounded at all because ~0.34 KB a row is ~365 MB/year at a heavy usage rate.
    async with async_session() as db:
        ledger_gone = await ads_repo.purge_mutations(db)
    if ledger_gone:
        deleted_total += ledger_gone
        logger.info(
            f"Retention: deleted {ledger_gone} rows from ads_mutation "
            f"(kept {ads_repo.MUTATION_RETENTION_DAYS} days)"
        )

    # **There is no second ads sweep any more, because there is no second table.** `ads_performance`
    # held one row set per window viewed and had grown to 105,755 rows / 17.1 MB — the largest table
    # in the database — which is why it needed a retention rule of its own. It is deleted: it cached
    # figures the daily rows already hold, and keeping both is what let a window nobody had fetched
    # exactly under-report Sponsored Brands spend by Rs 1,26,328. One grain needs one sweep.

    # **A DELETE does not shrink the file** — SQLite marks the pages free for reuse inside the
    # database, so a sweep that removes 40,000 rows leaves `df` unchanged and the disk as full as
    # it was. VACUUM returns them to the filesystem. Once a night, after the deletes, because it
    # rewrites the whole file and briefly locks it.
    if deleted_total:
        from app.ads import repository as ads_repo_vacuum

        async with async_session() as db:
            await ads_repo_vacuum.reclaim_space(db)

    logger.info(
        f"Retention sweep complete: {deleted_total} rows older than {days} days removed"
    )


#: When the nightly economics pull runs, **stated in IST and converted once** by `ist.utc_hhmm`.
#:
#: The previous value was `HOUR = 3` under a comment reading *"03:20 IST-ish (the box is UTC, so
#: this is wall-clock server time)"* — the misreading written down as a fact, saying IST and meaning
#: UTC in one sentence. `CronTrigger` takes no timezone here and evaluates in the server's local
#: time, which is UTC on this box, so that job was firing at **08:50 IST**: the middle of the working
#: morning rather than overnight. The ads one below was at 09:20 IST, which is how a nightly refresh
#: came to look like it had never run.
#:
#: 07:30 IST rather than earlier so it is genuinely after midnight IST (Amazon's daily data set has
#: settled) and still clear of the 06:00 *server-time* product scrape. Minute 30 rather than 0 for
#: the same reason the orders job starts 4 minutes in: nothing else should begin in the same second.
PORTFOLIO_REFRESH_IST = (7, 30)
#: FBA stock (on hand + every inbound state) from the Inventory API, for Projections' "To purchase"
#: and the Shipment tab. Seconds of read-only calls, after the sales pull so both halves are fresh.
FBA_INVENTORY_IST = (7, 45)
#: The evening read the nightly FBA plan uses (spec 2026-12-21): after the day's packing, before 20:30.
FBA_INVENTORY_EVENING_IST = (19, 45)
#: The nightly FBA packing plan update (app.shipment.plan_update), after the evening stock read and
#: outside the 9 am-7 pm plan lock, so daytime Projections edits reach the plan only at night.
PLAN_UPDATE_IST = (20, 30)


async def scheduled_portfolio_refresh():
    """Pull the Seller Central Economics figures once a night — **only the days not already held**.

    **Incremental, not a rolling refetch.** The store is keyed per DAY, so a night only has to add
    yesterday: ~15 minutes, against the ~45 a rolling 90-day refetch would cost in three ads
    reports on a box where the Ads tab's own job already runs for an hour. `run_incremental` is a
    no-op when the day is already there, so a second run the same night spends nothing.

    Skipped silently when SP-API is not configured — the app is expected to work without Amazon
    credentials, and the screen says so rather than the log filling with auth failures on every
    fresh install.

    Read the settings FRESH rather than using this module's import-time `settings`: that snapshot
    is bound once when the module loads, so a credential added to .env after start would never be
    seen.
    """
    if not get_settings().spapi_configured:
        logger.debug("Portfolio refresh skipped: SP-API is not configured")
        return

    from app.portfolio import refresh as portfolio_refresh

    result = await portfolio_refresh.run_incremental()
    if result.get("skipped"):
        logger.info("Portfolio refresh: every day is already held, nothing to fetch")
    elif result.get("refused"):
        logger.info("Portfolio refresh skipped: one is already running")
    elif result.get("error"):
        logger.warning("Portfolio refresh failed: %s", result["error"])
    else:
        logger.info(
            "Portfolio refresh: %d row(s) for %s..%s",
            result.get("rows", 0), result.get("window_start"), result.get("window_end"),
        )


#: **08:00 IST, as asked for** — see `PORTFOLIO_REFRESH_IST` for why these are stated in IST.
#:
#: 30 minutes after the portfolio pull rather than beside it. Both hit Amazon's reporting API and
#: both are minutes long (this one is ~50-60: four reports, since Amazon caps one at 31 days), so
#: overlapping them on a 951 MB box would double the peak for no benefit.
ADS_REFRESH_IST = (8, 0)

#: A second, afternoon pass that fills only what the morning run could not get — in practice a
#: Sponsored Brands report Amazon throttled. Six hours later the allowance has usually recovered, so a
#: throttled morning no longer means a whole day reading "not summable" or a manual Refresh.
ADS_RETRY_IST = (14, 0)


async def scheduled_ads_refresh():
    """Pull campaign, ad group and per-target performance once a night.

    **A 60-DAY window**, so every range the tab offers is answerable from stored rows with no fetch.
    Asked for as "every day lets scrape just last 60 days data once, and all the results can be shown
    as per that".

    Amazon caps one report at 31 days, so this is two chunks per ad product — **four reports, ~50-60
    minutes**, measured from one real 31-day daily report at 259,900 rows in 19.5 minutes. That is
    affordable at 03:50 because nothing else runs then, and **each chunk commits as it lands**: a
    throttled fourth report leaves the first three stored rather than losing the night, and
    `daily_range_complete` makes any range touching the gap decline to answer rather than sum short.

    It was 7 days, chosen because that is what a bid decision is taken on and it was a single report.
    The cost of the longer window is paid once a night by a machine; the benefit is that no window the
    owner picks costs him a 20-minute wait.

    **This job never edits a bid.** It refreshes the figures a rule is evaluated against; applying a
    rule stays a human pressing Preview and then Apply. A scheduled job that could move 299 live
    bids is one that moves them on a bad data day — the same reason the Portfolio tab never
    auto-applies a verdict.

    Reads the settings FRESH rather than the import-time snapshot, so credentials added to .env
    after start are seen.
    """
    if not get_settings().ads_configured:
        logger.debug("Ads refresh skipped: advertising is not configured")
        return

    from app.ads import refresh as ads_refresh

    # **60 days HELD, but only the last 14 plus any gap FETCHED.** Re-fetching all 60 was two reports
    # per ad type, and Amazon refused the second Sponsored Brands report on alternate nights — see
    # `ads_refresh.NIGHTLY_SETTLE_DAYS`.
    result = await ads_refresh.run(days=60, settle_days=ads_refresh.NIGHTLY_SETTLE_DAYS)
    if result.get("refused"):
        logger.info("Ads refresh skipped: one is already running")
    elif result.get("error"):
        logger.warning("Ads refresh failed: %s", result["error"])
    else:
        logger.info(
            "Ads refresh: %d campaign(s), %d performance row(s) for %s..%s",
            result.get("campaigns", 0), result.get("rows", 0),
            result.get("window_start"), result.get("window_end"),
        )


async def scheduled_ads_retry():
    """Fill any day the morning run missed. **Free when nothing is missing**: `only_if_missing`
    returns before the first Amazon call, so on a good day this job does nothing at all.

    Data only, like the morning job — it never reaches a bid.
    """
    if not get_settings().ads_configured:
        return

    from app.ads import refresh as ads_refresh

    result = await ads_refresh.run(days=60, only_if_missing=True)
    if result.get("skipped"):
        logger.info("Ads retry: nothing missing")
    elif result.get("refused"):
        logger.info("Ads retry skipped: a refresh is already running")
    else:
        logger.info("Ads retry: fetched %s (sb_error=%s)", result.get("fetched"),
                    result.get("sb_error"))


#: There is no Projections job: since 12 Oct 2026 that tab reads the Profit tab's stored daily
#: sales live, so the 07:30 IST portfolio refresh is what keeps it current.


#: **10:00 IST**, after the 07:30 portfolio and 08:00 ads jobs, so the
#: economics SKU map the repeat refresh reads is already current. Seven days, because a shipment can
#: land days after its purchase; the windows overlap and the upsert makes that safe.
REPEAT_REFRESH_IST = (10, 0)
#: Portfolio -> Analytics: the current and previous month, after the 07:30-08:00 reporting jobs.
ANALYTICS_REFRESH_IST = (9, 0)


async def scheduled_analytics_refresh():
    """Re-read the current and previous month for Portfolio -> Analytics. Read-only; never edits Amazon."""
    if not get_settings().spapi_configured:
        logger.debug("Analytics refresh skipped: SP-API is not configured")
        return
    from app.analytics import refresh as analytics_refresh

    result = await analytics_refresh.run_recent()
    logger.info("Analytics refresh: %s", result)


async def scheduled_repeat_refresh():
    """Pull the last 7 days of FBA shipments into the Repeat customers sub-tab.

    **This job never edits Amazon.** It reads a report and stores hashed order lines.
    """
    if not get_settings().spapi_configured:
        logger.debug("Repeat refresh skipped: SP-API is not configured")
        return

    from app.repeat import refresh as repeat_refresh

    result = await repeat_refresh.run_incremental()
    if result.get("error"):
        logger.warning("Repeat refresh failed: %s", result["error"])
    else:
        logger.info("Repeat refresh: %d line(s)", result.get("lines_stored", 0))

async def scheduled_fba_inventory():
    """Read FBA stock from Amazon's FBA Inventory API. Read-only; a failed read leaves the previous
    one current and is shown on the Projections tab."""
    if not get_settings().spapi_configured:
        logger.debug("FBA inventory skipped: SP-API is not configured")
        return
    from app.inventory import refresh as inventory_refresh

    result = await inventory_refresh.run("nightly")
    logger.info("FBA inventory: %s", result)


async def scheduled_plan_update():
    """Rewrite To Ship on the active plan from Projections and FBA stock. If the 19:45 read did not
    leave a good reading under 2 h old, read stock once more first; the job itself refuses (and
    writes nothing) if that fails too."""
    from app.database import async_session
    from app.inventory import refresh as inventory_refresh, repository as inv_repo
    from app.shipment import plan_update

    async with async_session() as db:
        good = await inv_repo.latest_good(db)
    stale = (good is None or good.finished_at is None
             or datetime.utcnow() - good.finished_at > plan_update.STOCK_MAX_AGE)
    if stale and get_settings().spapi_configured:
        logger.info("Plan update: stock reading is stale, reading again: %s",
                    await inventory_refresh.run("plan_update"))
    async with async_session() as db:
        # Dry until PLAN_UPDATE_LIVE=true: the first nights after a deploy only record what they would do.
        result = await plan_update.run(db, source="nightly", dry=not get_settings().plan_update_live)
    logger.info("Plan update: %s", {k: v for k, v in result.items() if k != "lines"})


async def scheduled_order_refresh():
    """Pull Amazon Easy Ship orders into the local tables, every 30 minutes.

    **30 minutes is the interval the owner asked for, and it costs almost nothing.**
    `getOrders` allows one call every 22.5 seconds — 3,840 a day — and this uses about
    3.8% of that: 48 runs of up to 3 pages. The manual Refresh button on the Orders tab
    spends one more call when someone wants it sooner.

    **It pages, and that is not optional.** Amazon caps a page at 100 orders and the
    measured actionable backlog is 371, so a single-page refresh would miss most of it.
    `ORDER_REFRESH_PAGES` must stay comfortably above the number of orders that can need
    work at once.

    **The window is wide because the fetch is bounded by STATUS, not by date.** This used to
    look back 14 days to keep the cost down, and that was precisely the bug: `getOrders`
    pages oldest-first, so a date-bounded window filled with `Delivered` orders and the ones
    needing work fell past the page cap. Filtering on `EasyShipShipmentStatuses` bounds the
    result by relevance, which makes a 90-day window cost the same 4 pages as a 14-day one
    while also catching an order that has been unshipped for three weeks.

    Skipped silently when a refresh is already running — `refresh.run` refuses and returns
    rather than raising, so an overlap with a long manual backfill is a no-op instead of an
    error in the log every half hour.
    """
    from app.orders import refresh

    # Read the settings FRESH rather than using this module's import-time `settings`.
    # That snapshot is bound once when the module loads, so a credential added to .env
    # after start — or cleared, as a test does — would never be seen. A job that runs
    # every 30 minutes for the life of the process should not be deciding on a value
    # captured at boot.
    if not get_settings().spapi_configured:
        # Not an error: the app is expected to work without Amazon credentials, and the
        # Orders tab says so on screen rather than the log filling with failures every
        # half hour on every fresh install.
        logger.debug("Order refresh skipped: SP-API is not configured")
        return

    result = await refresh.run(days=ORDER_REFRESH_DAYS, max_pages=ORDER_REFRESH_PAGES)
    if result.get("refused"):
        logger.info("Order refresh skipped: one is already running")
    elif result.get("error"):
        logger.warning("Order refresh failed: %s", result["error"])
    else:
        logger.info(
            "Order refresh: %d seen, %d new, %d updated, %d reconciled, %d itemised",
            result["orders_seen"], result["created"], result["updated"],
            result.get("reconciled", 0), result["items_fetched"],
        )


#: How often the Portfolio warm-up checks its caches. Inside the sheet's 5-minute share, so an edited
#: Active flag is rebuilt in the background rather than on the owner's next click.
PORTFOLIO_WARM_MINUTES = 5


def setup_scheduler():
    """Register the background jobs. Nothing runs unless a flag asks for it.

    **The guard is per-job rather than at the top, and that is deliberate.** This function used
    to return early on `not settings.scheduler_enabled`, which meant the only way to get the
    half-hourly orders refresh was to also wake the product scrape, the keyword track and the
    retention purge. Production runs with the master flag off precisely to keep those asleep on
    a 951 MB box with no swap, so the orders refresh needed its own switch.
    """
    if not (
        settings.scheduler_enabled
        or settings.order_refresh_enabled
        or settings.scrape_enabled
    ):
        return

    parts = []
    if settings.scheduler_enabled:
        scheduler.add_job(
            scheduled_product_scrape,
            CronTrigger(hour=settings.daily_scrape_hour, minute=settings.daily_scrape_minute),
            id="daily_product_scrape",
            replace_existing=True,
        )

        # Wrap with % 24 — a daily_scrape_hour of 23 would otherwise build an
        # invalid CronTrigger(hour=24) and crash scheduler setup at startup.
        keyword_hour = (settings.daily_scrape_hour + 1) % 24
        scheduler.add_job(
            scheduled_keyword_track,
            CronTrigger(hour=keyword_hour, minute=30),
            id="daily_keyword_track",
            replace_existing=True,
        )

        # Purge after both scrapes so a run is never competing with deletes.
        purge_hour = (settings.daily_scrape_hour + 3) % 24
        scheduler.add_job(
            scheduled_purge_old_history,
            CronTrigger(hour=purge_hour, minute=15),
            id="daily_history_purge",
            replace_existing=True,
        )
        parts += [
            f"products at {settings.daily_scrape_hour:02d}:{settings.daily_scrape_minute:02d}",
            f"keywords at {keyword_hour:02d}:30",
            f"history purge at {purge_hour:02d}:15 (retention {settings.data_retention_days}d)",
        ]

    elif settings.scrape_enabled:
        # **The product scrape ALONE**, for the Portfolio tab's star ratings.
        #
        # `elif`, because the master flag already registers a scrape above and two jobs scraping
        # 262 ASINs on a 951 MB box is the wedge this app has already survived once. This branch is
        # for the configuration production actually runs: master off, one job on.
        #
        # The ratings feed a verdict, and they were SIX DAYS old because the master flag kept this
        # asleep — every scrape in `rating_history` was manual. 05:00 IST so it finishes before the
        # portfolio job reads the table at 07:30; stated in IST and converted once, because
        # `CronTrigger` takes no timezone and this box runs UTC.
        scrape_hour, scrape_minute = ist.utc_hhmm(
            settings.scrape_ist_hour, settings.scrape_ist_minute
        )
        scheduler.add_job(
            scheduled_product_scrape,
            CronTrigger(hour=scrape_hour, minute=scrape_minute),
            id="daily_product_scrape",
            replace_existing=True,
            # A scrape can run for minutes; a second one starting alongside is what wedged the box.
            # `run_scrape` refuses a concurrent start anyway, but coalescing stops APScheduler
            # queueing a missed run to fire the moment the first finishes.
            max_instances=1,
            coalesce=True,
        )
        parts.append(
            "products at "
            + ist.label(settings.scrape_ist_hour, settings.scrape_ist_minute)
        )

    # Every 30 minutes, and jittered by starting 4 minutes in rather than on the hour, so
    # an order refresh never begins in the same second as the 06:00 product scrape on a
    # 951 MB box.
    #
    # Registered on EITHER flag: `order_refresh_enabled` lets production run this alone, while
    # `scheduler_enabled` keeps it working for any installation that never learns about the
    # second flag.
    scheduler.add_job(
        scheduled_order_refresh,
        IntervalTrigger(minutes=ORDER_REFRESH_MINUTES, start_date=None),
        id="order_refresh",
        replace_existing=True,
        # A slow run must not stack up behind itself. refresh.run refuses a concurrent
        # start anyway, but coalescing keeps APScheduler from queueing missed runs.
        max_instances=1,
        coalesce=True,
    )
    parts.append(f"orders every {ORDER_REFRESH_MINUTES}m")

    # Registered on the SAME pair of flags as the orders refresh, and for the same reason:
    # production runs `SCHEDULER_ENABLED=false` to keep the 06:00 product scrape, the 07:30
    # keyword track and the 09:15 purge asleep on a 951 MB box. The Portfolio tab needs its
    # nightly pull without waking any of those, and one Data Kiosk query a night is a rounding
    # error against the rate budget.
    # **`ist.utc_hhmm` is what makes the times above mean what they say.** CronTrigger has no
    # timezone here and the box runs UTC, so passing an IST hour straight through is the bug this
    # converts away — it shifted both nightly jobs into the working morning.
    portfolio_utc = ist.utc_hhmm(*PORTFOLIO_REFRESH_IST)
    scheduler.add_job(
        scheduled_portfolio_refresh,
        CronTrigger(hour=portfolio_utc[0], minute=portfolio_utc[1]),
        id="portfolio_refresh",
        replace_existing=True,
        # A slow run must not stack up behind itself. `refresh.run` refuses a concurrent start
        # anyway, but coalescing keeps APScheduler from queueing missed runs after a restart.
        max_instances=1,
        coalesce=True,
    )
    parts.append(f"portfolio at {ist.label(*PORTFOLIO_REFRESH_IST)}")

    # Same flag pair: a read-only call that never writes to Amazon.
    inventory_utc = ist.utc_hhmm(*FBA_INVENTORY_IST)
    scheduler.add_job(
        scheduled_fba_inventory,
        CronTrigger(hour=inventory_utc[0], minute=inventory_utc[1]),
        id="fba_inventory_refresh",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    parts.append(f"FBA stock at {ist.label(*FBA_INVENTORY_IST)}")

    # The evening read and the plan update it feeds. Same flag pair: the read is read-only, and the
    # update writes only this app's plan rows, never anything at Amazon.
    evening_utc = ist.utc_hhmm(*FBA_INVENTORY_EVENING_IST)
    scheduler.add_job(
        scheduled_fba_inventory,
        CronTrigger(hour=evening_utc[0], minute=evening_utc[1]),
        id="fba_inventory_refresh_evening",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    plan_utc = ist.utc_hhmm(*PLAN_UPDATE_IST)
    scheduler.add_job(
        scheduled_plan_update,
        CronTrigger(hour=plan_utc[0], minute=plan_utc[1]),
        id="plan_update",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    parts.append(f"FBA stock again at {ist.label(*FBA_INVENTORY_EVENING_IST)}, "
                 f"plan update at {ist.label(*PLAN_UPDATE_IST)}")

    # Same flag pair again. The Ads tab needs current figures for its rules; it refreshes DATA
    # only and never edits a bid, so running it unattended is as safe as the portfolio pull.
    ads_utc = ist.utc_hhmm(*ADS_REFRESH_IST)
    scheduler.add_job(
        scheduled_ads_refresh,
        CronTrigger(hour=ads_utc[0], minute=ads_utc[1]),
        id="ads_refresh",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # **Both times, IST and UTC.** `journalctl` stamps UTC, the intent is IST, and printing one
    # leaves the next reader to redo the arithmetic that was wrong here for the life of the feature.
    parts.append(f"ads at {ist.label(*ADS_REFRESH_IST)}")

    retry_utc = ist.utc_hhmm(*ADS_RETRY_IST)
    scheduler.add_job(
        scheduled_ads_retry,
        CronTrigger(hour=retry_utc[0], minute=retry_utc[1]),
        id="ads_refresh_retry",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    parts.append(f"ads gap-fill at {ist.label(*ADS_RETRY_IST)}")

    # Same flag pair again: a report read that never writes to Amazon.
    repeat_utc = ist.utc_hhmm(*REPEAT_REFRESH_IST)
    scheduler.add_job(
        scheduled_repeat_refresh,
        CronTrigger(hour=repeat_utc[0], minute=repeat_utc[1]),
        id="repeat_refresh",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    parts.append(f"repeat customers at {ist.label(*REPEAT_REFRESH_IST)}")

    # Keeps the Portfolio sub-tabs' answers built (see `app/portfolio/warm.py`): every few minutes,
    # first a minute after start so a deploy does not leave the first click to pay the build.
    # Read-only, and only version checks when nothing has changed.
    from app.portfolio import warm as portfolio_warm
    scheduler.add_job(
        portfolio_warm.warm,
        IntervalTrigger(minutes=PORTFOLIO_WARM_MINUTES),
        id="portfolio_warm",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now() + timedelta(seconds=60),
    )
    parts.append(f"portfolio warm-up every {PORTFOLIO_WARM_MINUTES}m")

    analytics_utc = ist.utc_hhmm(*ANALYTICS_REFRESH_IST)
    scheduler.add_job(
        scheduled_analytics_refresh,
        CronTrigger(hour=analytics_utc[0], minute=analytics_utc[1]),
        id="analytics_refresh",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    parts.append(f"analytics at {ist.label(*ANALYTICS_REFRESH_IST)}")

    scheduler.start()
    # Built from `parts` rather than one f-string: `keyword_hour` and `purge_hour` only exist
    # when the master flag is on, so interpolating them unconditionally would raise NameError
    # on the orders-only path — a crash at startup on exactly the configuration production uses.
    logger.info("Scheduler started: %s", ", ".join(parts))
