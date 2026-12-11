"""The Ads tab: campaign performance, and bulk bid edits by rule.

**The only router in this app that changes something at Amazon.** Every other feature reads Amazon
and writes our own records. `POST /ads/apply` sends bids, so the shape of this module is dictated by
one requirement: nothing reaches Amazon that the owner has not seen and approved.

That is why there are two endpoints rather than one. `POST /ads/preview` computes a plan and stores
nothing; `POST /ads/apply` takes the plan's approved rows and sends them. Merging them into a single
"run this rule" call would mean the first click both computed and applied — and the owner's real rule
matches 299 rows carrying Rs 102,945 of weekly spend.

**No route here calls Amazon for READ data.** The targeting report takes ~5.5 minutes to generate, so
every read serves stored rows and `POST /ads/refresh` starts the background job. The exceptions are
`apply` and `undo`, which necessarily talk to Amazon — and even they read the LIVE bid first, because
applying a percentage to a stale number silently undoes someone's manual edit.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import ist, permissions
from app.ads import logic, progress, refresh, repository, spapi_ads
from app.config import get_settings
from app.database import get_db
from app.portfolio.ads import AdsError, AdsNotConfigured
from app.routers.auth import require_area
from app.shipment import documents

router = APIRouter(prefix="/ads")
logger = logging.getLogger(__name__)

#: The presets the window bar offers. 7/14/30 are SINGLE reports and therefore attribution-exact;
#: above 31 days Amazon needs several reports and the sum is slightly conservative for attributed
#: sales. Those three are what a bid decision should be taken on.
PRESET_DAYS = (7, 14, 30)

#: The hard ceiling on a custom range. 60 because "data of last 60 days is valid for advertisement
#: optimisation" — the owner's requirement — and because a 90-day window would be three chained
#: reports for a number that is less exact than the 7-day one.
MAX_WINDOW_DAYS = 60


#: How each ad product is named to a person. `sp`/`sb` are Amazon's own tokens and mean nothing to
#: the owner, and a refusal that says "sb is missing 25 days" is a refusal he cannot act on.
PRODUCT_NAMES = {"sp": "Sponsored Products", "sb": "Sponsored Brands", "sd": "Sponsored Display",
                 "product": "The product-ad (SKU) report"}


def product_name(product: str) -> str:
    """A readable name for an ad product, falling back to the raw token.

    Falls back rather than raising: a product Amazon adds tomorrow should appear in a message by its
    own name, not crash the sentence explaining why the screen is empty.
    """
    return PRODUCT_NAMES.get(product, product)


def _gap_sentence(completeness: dict) -> str:
    """Why a window is not summable, in words the owner can act on.

    **Built here rather than in the template because two places need the identical sentence** — this
    module's `/ads/preview` refusal and the screen's window note — and a refusal that disagrees with
    the note above it is the defect this whole change is about.

    Empty string when the range is complete, so a caller can append it unconditionally.
    """
    if completeness.get("complete"):
        return ""
    if not completeness.get("products"):
        return "Nothing has been fetched yet — press Refresh from Amazon."

    parts = []
    for product, count in sorted(completeness.get("missing_count", {}).items()):
        held = (completeness.get("held") or {}).get(product)
        span = f", holds {held[0]} to {held[1]}" if held else ", holds nothing yet"
        parts.append(f"{product_name(product)} is missing {count} of these days{span}")
    return "; ".join(parts) + ". Press Refresh from Amazon."


def _window(start: str | None, end: str | None, days: int | None,
            *, today: date | None = None) -> tuple[str, str]:
    """Resolve and VALIDATE a requested window. Raises `ValueError` with a readable reason.

    Two bounds:

    * **at most 60 days**, the owner's stated horizon for optimisation data.
    * **ending today at the latest** — and NOT yesterday, which is what it used to be.

    **Today is allowed because Amazon answers for it.** Verified against the live API: a report for
    today returns HTTP 200 and real figures. What today is not is SETTLED — a click costs immediately
    while its attributed sale can arrive hours later, so a window ending today reads a lower ROAS
    than it will tomorrow. The screen labels that rather than forbidding it: refusing to show today's
    spend at all is the wrong trade for a dashboard whose purpose is watching spend, and the owner
    asked for near-real-time explicitly.

    **"Today" is the IST today.** On `date.today()` this box answers with the UTC date, so between
    00:00 and 05:30 IST it would refuse the owner's actual today as "in the future" — the same
    5.5-hour seam that shifted the date picker and back-dated a GST invoice. See `app/ist.py`.
    """
    latest = today or ist.today()

    if start and end:
        try:
            first = date.fromisoformat(start)
            last = date.fromisoformat(end)
        except ValueError:
            raise ValueError("Dates must be YYYY-MM-DD.")
        if first > last:
            raise ValueError(f"The window starts ({start}) after it ends ({end}).")
        if last > latest:
            raise ValueError(
                f"{end} is in the future — the latest day Amazon can report is "
                f"{latest.isoformat()}."
            )
        span = (last - first).days + 1
        if span > MAX_WINDOW_DAYS:
            raise ValueError(
                f"That window is {span} days; this tab reads at most {MAX_WINDOW_DAYS}."
            )
        return start, end

    requested = int(days or 7)
    if requested < 1 or requested > MAX_WINDOW_DAYS:
        raise ValueError(f"Pick between 1 and {MAX_WINDOW_DAYS} days.")
    return refresh.default_window(requested, today=today)


def _ist_hhmm(iso) -> str:
    """A ledger timestamp (stored UTC) as the IST time the owner reads, "10:42"."""
    try:
        return ist.to_ist(datetime.fromisoformat(str(iso))).strftime("%H:%M")
    except (TypeError, ValueError):
        return ""


def _plain(value):
    """10.0 -> "10", 2.5 -> "2.5", a word unchanged. The sentence is the rule's IDENTITY for the
    once-a-day guard, so a saved amount read back as 10.0 must say the same as the 10 the screen sent."""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return value


def _condition_words(condition) -> str:
    """One condition in words. Numbers read plainly; a SKU channel reads by its label; text quoted."""
    field_key = condition.get("field")
    meta = logic.ALL_FIELDS.get(field_key, {})
    field = meta.get("label", field_key)
    operators = logic.operators_for(field_key)
    operator = operators.get(condition.get("op"), condition.get("op"))
    value = condition.get("value")
    if meta.get("kind") == "choice":
        value = meta["choices"].get(str(value or "").strip().lower(), value)
    elif meta.get("kind") == "text":
        value = f'"{str(value or "").strip()}"'
    else:
        value = _plain(value)
    return f"{field} {operator} {value}"


def _window_key(body) -> str | None:
    """`start..end` of the window a rule was previewed on, or None when the request did not say."""
    start, end = str(body.get("start") or "")[:10], str(body.get("end") or "")[:10]
    return f"{start}..{end}" if start and end else None


async def _rules_with_runs(db) -> list[dict]:
    """The saved rules, each with `ran_today`: `{"start..end": applied-at}` for today (IST).

    The panel greys a rule that ran today ON THE WINDOW ON SCREEN — the rule's sentence is its
    identity, the same one the once-a-day limit uses."""
    rules = await repository.load_rules(db)
    ran = await repository.ran_today_by_rule(db, logic.ist_day(datetime.utcnow()))
    for r in rules:
        sentence = _rule_summary(r["conditions"], r["action"], r["amount"],
                                 level=r.get("level") or logic.LEVEL_KEYWORD)
        r["sentence"] = sentence
        r["ran_today"] = ran.get(sentence, {})
    return rules


def _rule_summary(conditions, action: str, amount, level: str = logic.LEVEL_KEYWORD) -> str:
    """The rule in words, stored on every ledger row — and, since 22 Oct 2026, the rule's identity.

    So the history reads without joining to a rule that may since have been edited or deleted —
    "spend>100, 1<roas<3, decrease 10%" is what the owner recognises three weeks later. The
    once-a-day guard compares these sentences, so numbers are written plainly (`_plain`): the same
    rule must always produce the same sentence.
    """
    amount = _plain(amount) if not logic.is_state_action(action) else amount
    parts = [_condition_words(condition) for condition in conditions or ()]
    # **A product rule says so first.** The sentence is the rule's identity for the once-a-day limit,
    # and "Spend > 500 -> turn OFF" means a different thing on a SKU than on a keyword. Keyword
    # sentences are unchanged, so every stored ledger row keeps matching its rule.
    prefix = {logic.LEVEL_PRODUCT: "Products: ", logic.LEVEL_SEARCH: "Search terms: "}.get(level, "")
    if action == logic.ACTION_NEGATE:
        return f"{prefix}{', '.join(parts)} -> add as negative"
    # **A state rule does not read "-> bid ...".** It is stored on every ledger row and is what the
    # owner recognises three weeks later, so "spend > 1000, roas < 1 -> bid set_state" would describe
    # the wrong action entirely.
    if logic.is_state_action(action):
        state = str(amount).strip().upper()
        verb = "turn OFF (pause)" if state == logic.STATE_PAUSED else "turn ON (enable)"
        return f"{prefix}{', '.join(parts)} -> {verb}"

    verb = {
        logic.ACTION_INCREASE_PCT: f"increase {amount}%",
        logic.ACTION_DECREASE_PCT: f"decrease {amount}%",
        logic.ACTION_INCREASE_ABS: f"increase by {amount}",
        logic.ACTION_DECREASE_ABS: f"decrease by {amount}",
        logic.ACTION_SET: f"set to {amount}",
    }.get(action, action)
    return f"{prefix}{', '.join(parts)} -> bid {verb}"


# ─── Reads ───────────────────────────────────────────────────────────────────


@router.get("")
async def ads_dashboard(
    request: Request,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
    campaign_id: str | None = None,
    include_paused: bool = False,
    show_automated: bool = False,
    ad_product: str | None = None,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """The campaign list with per-campaign performance for one window. Reads stored rows only.

    **Campaigns optimised by M19 or Amazon are hidden by default** (`show_automated=false`), and
    `logic.plan_run` refuses them regardless of this flag. Measured: they are 59% of the target rows
    and 1.8% of the spend, and a bid we set in them gets overwritten — so hiding them shrinks the
    working set and removes a conflict at the same time. The flag only affects the LIST; it cannot
    make them editable.

    **Paused campaigns are hidden by DEFAULT** (`include_paused=false`). Measured on the live
    account: all 11 paused campaigns carry Rs 0 of spend, so hiding them cannot conceal money, and a
    screen whose purpose is editing bids should not lead with rows nothing can be bid on. It stays a
    parameter rather than a hard rule because a campaign paused today may have spent earlier in the
    window.

    **An uncached window returns EMPTY rather than fetching**, with `cached: false` so the screen can
    offer the button. A GET that started a 6-minute report would hold the connection open, and a
    second page load would start a second report.

    **`ad_product` narrows to one product and is opt-in.** It exists for the case that produced this
    parameter: a throttled Sponsored Brands report left `sb` 24 days behind `sp`, so the mixed window
    was correctly refused while 482,578 current Sponsored Products rows sat unreadable. When it is
    set the response says so (`ad_product`, `excludes`) and the screen bands the whole table, because
    a figure that silently omits 28% of spend is worse than no figure. `POST /ads/preview` does NOT
    accept it — see there.
    """
    try:
        window_start, window_end = _window(start, end, days)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    settings = get_settings()

    # A product we have never held rows for is a typo, not an empty account. Answering with zeroes
    # would read as "no Sponsored Brands spend" rather than "there is no such product".
    # Which days are held, per product — read ONCE, and every completeness answer, coverage span and
    # product list below comes from it. Asked separately it was ~10 scans of the whole table per click.
    held = await repository.held_days_by_product(db)
    known_products = sorted(held)
    if ad_product and ad_product not in known_products:
        return JSONResponse(
            {"error": f"Unknown ad product {ad_product!r}. Held: "
                      f"{', '.join(known_products) or 'none yet'}."},
            status_code=400,
        )

    # **ONE source: the per-day rows.**
    #
    # There used to be two — a per-window table read when that exact range had been fetched, and this
    # sum otherwise — and they disagreed by **28% of spend**, because Sponsored Brands was only ever
    # written to the window table. Which figure you got depended on whether somebody had happened to
    # fetch that exact range: 22-28 Aug reported Rs 4,44,550 and 22-29 Aug, a strict superset,
    # reported Rs 3,34,300.
    #
    # Any range inside the daily coverage is instant and needs no Amazon call, which was always the
    # point of the per-day grain; what has gone is the second path that could disagree with it.
    # `daily_range_complete` checks EVERY day rather than the endpoints, so a range with an interior
    # gap declines to answer instead of summing short.
    completeness = await repository.range_completeness(db, window_start, window_end, held=held)

    # **When one product is asked for, only THAT product's days gate the answer.** The whole point of
    # the opt-in: `sp` is complete for this window and `sb` is 24 days behind, so requiring both would
    # refuse the very view that exists to show the half that is current.
    if ad_product:
        complete = ad_product not in completeness["missing_count"]
    else:
        complete = completeness["complete"]

    # **The campaign list needs only per-campaign totals, summed in SQL** (`campaign_totals`): summing
    # every keyword row here took 2.4 s for 30 days and made the 7d/14d/30d buttons slow. The keyword
    # rows themselves are read only when ONE campaign is asked for, which is when they are shown.
    rows = []
    totals_by_campaign: dict[str, dict] = {}
    if complete and campaign_id:
        rows = await repository.sum_daily(
            db, window_start, window_end, campaign_ids=[campaign_id], ad_product=ad_product,
        )
        if rows:
            rows = await repository.attach_names(db, rows)
    elif complete:
        totals_by_campaign = await repository.campaign_totals(
            db, window_start, window_end, ad_product=ad_product)
    cached = complete

    campaigns = await repository.load_campaigns(db, include_paused=include_paused)
    automated_total = sum(1 for c in campaigns if c.get("automated"))
    if not show_automated:
        campaigns = [c for c in campaigns if not c.get("automated")]
    # The other product's campaigns are REMOVED, not shown at zero. Left in, six Sponsored Brands
    # campaigns would read "Rs 0 spend" beside a total that excludes them by design — which is the
    # same "0 means no spend" misreading the Portfolio tab's three-state ACOS exists to avoid.
    if ad_product:
        campaigns = [c for c in campaigns if (c.get("ad_product") or "sp") == ad_product]

    # Roll the report rows up per campaign. Summed from the SAME rows the table shows, never a
    # second query — the Orders tab's "86 orders beside 87 lines" was exactly that mistake.
    per_campaign: dict[str, dict] = dict(totals_by_campaign)
    for row in rows:
        bucket = per_campaign.setdefault(row["campaign_id"], {
            "spend": 0.0, "sales": 0.0, "clicks": 0, "impressions": 0, "orders": 0, "rows": 0,
        })
        bucket["spend"] += row["spend"]
        bucket["sales"] += row["sales"]
        bucket["clicks"] += row["clicks"]
        bucket["impressions"] += row["impressions"]
        bucket["orders"] += row["orders"]
        bucket["rows"] += 1

    for campaign in campaigns:
        totals = per_campaign.get(campaign["campaign_id"]) or {}
        spend = round(totals.get("spend") or 0.0, 2)
        sales = round(totals.get("sales") or 0.0, 2)
        campaign.update({
            "spend": spend,
            "sales": sales,
            "clicks": totals.get("clicks") or 0,
            "impressions": totals.get("impressions") or 0,
            "orders": totals.get("orders") or 0,
            "targets": totals.get("rows") or 0,
            # None, not 0 — a campaign with no spend has no ROAS, and 0 would sort it alongside the
            # genuinely terrible ones.
            "roas": (sales / spend) if spend else None,
            "acos": (spend / sales) if sales else None,
        })

    total_spend = round(sum(c["spend"] for c in campaigns), 2)
    total_sales = round(sum(c["sales"] for c in campaigns), 2)

    # Read once each: `refresh.status()` was being called twice, so a refresh finishing between the
    # two calls could return a running bar beside a finished error.
    live_refresh = refresh.status()
    stored_refresh = await repository.last_refresh(db) or {}

    return {
        "window": [window_start, window_end],
        "cached": cached,
        # **`derived` and `windows_available` are gone with the table they described.**
        # `derived` distinguished "read from a fetched window" from "summed from daily rows" — a
        # distinction worth drawing while both existed and meaningless now that every figure is
        # summed. `windows_available` listed the exact ranges somebody had fetched; the daily
        # coverage below supersedes it, because what makes a range instant is the days held, not
        # whether anyone happened to request those endpoints.
        #
        # The span of per-day rows held. **Kept for the prose "we hold X to Y", and it GATES
        # NOTHING** — it is merged across products, and the screen trusting it to mark a preset
        # "instant" is the bug being fixed here: it promised summed-instantly for three windows the
        # server refused, because `sp` spanned 59 days while `sb` held 7.
        "daily_coverage": ([min(min(d) for d in held.values()), max(max(d) for d in held.values())]
                           if any(held.values()) else []),
        # Per product, so a note can say WHICH report is behind and by how much.
        "daily_coverage_by_product": {
            product: [min(days), max(days)] for product, days in sorted(held.items()) if days
        },
        # **The same computation the server gates on**, for the window on screen and for each preset
        # button. One rule, one answer — see `repository.daily_range_complete`.
        "window_completeness": completeness,
        # The gap in words, built SERVER-side so the screen's note and `/ads/preview`'s refusal are
        # the same sentence rather than two descriptions that can drift apart.
        "gap_sentence": _gap_sentence(completeness),
        # Readable product names, sent rather than hardcoded in the template — a product Amazon adds
        # would otherwise render as "sd" on screen while the server knew its name.
        "product_names": dict(PRODUCT_NAMES),
        # Keyed by STRING because JSON object keys are strings, and the RANGE travels with it so the
        # browser's clock cannot disagree with the server about which 7 days "7d" means.
        "preset_completeness": {
            str(preset): {
                "start": preset_start,
                "end": preset_end,
                **await repository.range_completeness(db, preset_start, preset_end, held=held),
            }
            for preset in PRESET_DAYS
            for preset_start, preset_end in (refresh.default_window(preset),)
        },
        "preset_days": list(PRESET_DAYS),
        "max_window_days": MAX_WINDOW_DAYS,
        "configured": settings.ads_configured,
        "include_paused": include_paused,
        "show_automated": show_automated,
        # Which product this answer covers, and what it therefore leaves out. `excludes` is a LIST of
        # the other products rather than a boolean, so a Sponsored Display view would name both.
        "ad_product": ad_product,
        "excludes": [p for p in known_products if p != ad_product] if ad_product else [],
        "known_products": known_products,
        # How many were hidden, so the screen can offer the toggle with a number rather than
        # leaving their absence unexplained.
        "automated_hidden": 0 if show_automated else automated_total,
        "campaigns": campaigns,
        "rows": rows if campaign_id else [],
        "totals": {
            "spend": total_spend,
            "sales": total_sales,
            "roas": (total_sales / total_spend) if total_spend else None,
            "acos": (total_spend / total_sales) if total_sales else None,
            "campaigns": len(campaigns),
            # Keyword and target rows in the window: counted by the SQL totals when the list is shown.
            "targets": len(rows) if campaign_id else sum(b["rows"] for b in totals_by_campaign.values()),
            "sp_campaigns": sum(1 for c in campaigns if c.get("ad_product", "sp") == "sp"),
            "sb_campaigns": sum(1 for c in campaigns if c.get("ad_product") == "sb"),
        },
        "fields": logic.FIELDS,
        "operators": logic.OPERATORS,
        # SKU rules: their fields (no bid; channel and SKU/ASIN text) and the operators of the two
        # non-numeric kinds. From the server, like `fields`, so the screen holds no second copy.
        "product_fields": logic.PRODUCT_FIELDS,
        "search_fields": logic.SEARCH_FIELDS,
        "kind_operators": logic.KIND_OPERATORS,
        "actions": list(logic.ACTIONS),
        "guardrails": await repository.load_guardrails(db),
        "rules": await _rules_with_runs(db),
        "runs": await repository.load_runs(db, limit=10),
        "refresh": live_refresh,
        # **The stored record, so the reason survives a restart.** `refresh.status()` is a module-level
        # dict; a deploy between the failure and the page load is exactly how the SB throttle came to
        # be invisible on 1 Sep, and the app cannot depend on nobody restarting it.
        "last_refresh": stored_refresh,
        # Reported separately from `error`: an SB failure leaves the Sponsored Products figures
        # entirely current, so the screen must be able to say "SP is fine, SB is stale" rather than
        # "the refresh failed".
        #
        # **The LIVE state wins while a refresh is running**, because it is the fresher fact; the
        # stored row answers afterwards. Preferring the stored row would show the previous run's
        # error over a running one's progress.
        "sb_error": (live_refresh.get("sb_error")
                     or ("" if live_refresh.get("running") else stored_refresh.get("sb_error", ""))),
        "grant": grant.areas if hasattr(grant, "areas") else [],
    }


@router.get("/ad-groups")
async def ad_groups(
    campaign_id: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
    include_paused: bool = False,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Ad groups for one campaign, WITH their performance for the window.

    The numbers are rolled up from the target rows rather than stored, so an ad group's spend is by
    definition the sum of the keywords and targets beneath it. Two independent figures sitting one
    above the other would visibly fail to add up — the defect class the Orders tab hit when it
    reported 86 orders beside 87 lines.
    """
    try:
        window = _window(start, end, days)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    return {
        "campaign_id": campaign_id,
        "window": list(window),
        "ad_groups": await repository.load_ad_groups(
            db, campaign_id, window=window, include_paused=include_paused,
        ),
    }


@router.get("/targets")
async def targets(
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
    campaign_id: str | None = None,
    ad_group_id: str | None = None,
    ad_product: str | None = None,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Keyword and target rows for one campaign or ad group, for the deepest level.

    Takes `ad_product` for the same reason `GET /ads` does: expanding a campaign inside a Sponsored
    Products-only view must show that campaign's rows rather than an empty table. Reads only.
    """
    try:
        window_start, window_end = _window(start, end, days)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    # Summed from the per-day rows, the one source. See `GET /ads` for why there is no longer a
    # per-window table to prefer. When one product is asked for, only that product's days gate it —
    # the same rule as the dashboard, or drilling into a visible campaign would come back empty.
    completeness = await repository.range_completeness(db, window_start, window_end)
    complete = (ad_product not in completeness["missing_count"]
                if ad_product else completeness["complete"])
    rows = []
    if complete:
        rows = await repository.sum_daily(
            db, window_start, window_end,
            campaign_ids=[campaign_id] if campaign_id else None,
            ad_group_ids=[ad_group_id] if ad_group_id else None,
            ad_product=ad_product,
        )
    rows = await repository.attach_names(db, rows)
    return {"window": [window_start, window_end], "rows": rows, "count": len(rows),
            "ad_product": ad_product}


@router.get("/refresh-status")
async def refresh_status(grant=Depends(require_area(permissions.ADS))):
    """Progress for the banner. Polled every few seconds while a refresh runs."""
    return refresh.status()


@router.post("/refresh")
async def start_refresh(
    request: Request,
    grant=Depends(require_area(permissions.ADS)),
):
    """Start the background refresh for a window. Returns immediately.

    **Refuses rather than queueing** when one is already running: two concurrent reports double the
    wait and race on the same rows.
    """
    body = {}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - an empty body is a valid "refresh the default window"
        body = {}

    try:
        window_start, window_end = _window(body.get("start"), body.get("end"), body.get("days"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    started = refresh.start(start=window_start, end=window_end,
                            freshen_days=refresh.MANUAL_FRESHEN_DAYS)
    if not started:
        return JSONResponse(
            {"error": "A refresh is already running.", "status": refresh.status()},
            status_code=409,
        )
    return {"started": True, "window": [window_start, window_end], "status": refresh.status()}


# ─── Rules: preview and apply ────────────────────────────────────────────────


@router.post("/preview")
async def preview(
    request: Request,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Compute what a rule WOULD change. **Sends nothing to Amazon and stores nothing.**

    Returns the full change list so the screen can show every `old -> new` and let the owner
    deselect rows. `blocked` refuses the whole rule (a guardrail breach); `skipped` lists individual
    rows that cannot be written, each with its reason — a row silently missing from a 299-row run is
    indistinguishable from a bug.

    **This route does NOT accept `ad_product`, and that omission is deliberate.** `GET /ads` takes it
    so the owner can read the Sponsored Products figures while a throttled Sponsored Brands report
    leaves `sb` behind. A RULE may not run on that view: a rule blind to 28% of spend is exactly the
    Rs 1,26,328 failure — the same rule found 1,005 changes including 296 SB rows on one window and
    743 with none on another — and this is the one route in this app that spends money. Refused
    explicitly rather than ignored, because a parameter silently dropped here would read as working.
    """
    body = await request.json()

    if body.get("ad_product"):
        return JSONResponse(
            {"error": "A rule cannot be previewed for one ad product only. The Sponsored "
                      "Products-only view is for reading; a rule needs every product's spend, "
                      "because a bid change decided without 28% of the data is the mistake this "
                      "guard exists to prevent. Refresh the window instead."},
            status_code=400,
        )

    try:
        window_start, window_end = _window(body.get("start"), body.get("end"), body.get("days"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    level = body.get("level") or logic.LEVEL_KEYWORD
    if level == logic.LEVEL_PRODUCT:
        return await _preview_products(db, body, window_start, window_end)
    if level != logic.LEVEL_KEYWORD:
        return JSONResponse({"error": f"Unknown rule level {level!r}."}, status_code=400)

    # Summed from the per-day rows, which is now the ONLY source — and on this route that mattered
    # most. It used to prefer a per-window table that held Sponsored Brands while the daily rows did
    # not, so the same rule found **1,005 changes including 296 SB rows** on a fetched window and
    # **743 with none** on a derived one. 296 live Sponsored Brands bids were invisible to a rule
    # meant to act on them, on the one route in this app that spends money.
    completeness = await repository.range_completeness(db, window_start, window_end)
    rows = []
    if completeness["complete"]:
        rows = await repository.sum_daily(
            db, window_start, window_end,
            campaign_ids=body.get("campaign_ids") or None,
            ad_group_ids=body.get("ad_group_ids") or None,
        )
    if not rows:
        # **Name the product and the gap.** "Refresh that window first" was true and unhelpful: it
        # read as "nobody has fetched this" when in fact 482,578 Sponsored Products rows were stored
        # and one throttled report was the whole problem. The owner cannot act on the generic form.
        return JSONResponse(
            {"error": f"No performance data for {window_start}..{window_end}. "
                      f"{_gap_sentence(completeness)}",
             "completeness": completeness},
            status_code=400,
        )
    rows = await repository.attach_names(db, rows)

    # The TRUE current bid and the once-per-day guard, both from our own ledger — **no Amazon call.**
    # One query serves two purposes; see `logic.plan_run`'s docstring for why they are separate facts.
    #
    # **A state rule asks the STATE ledger instead, because the bid one cannot answer.**
    # `last_applied_bids` filters `new_bid IS NOT NULL` — which is what correctly stops a paused row
    # being served as the true current bid, and is exactly what makes it blind to a pause. Reusing it
    # here would leave the guard silently inert while the screen still rendered the guarded-row
    # machinery. See `repository.last_applied_states`.
    action = body.get("action") or ""
    entity_ids = [r["entity_id"] for r in rows]
    applied_today = await (
        repository.last_applied_states(db, entity_ids) if logic.is_state_action(action)
        else repository.last_applied_bids(db, entity_ids)
    )

    # **The once-a-day guard is per RULE** (22 Oct 2026): the rule is identified by its sentence, the
    # same text every ledger row stores, so a keyword another rule moved today stays appliable (with
    # a note) while this rule's own repeat is held back. See `logic.plan_run`.
    rule = _rule_summary(body.get("conditions"), body.get("action"), body.get("amount"))
    today_changes = await repository.changes_today(db, entity_ids, logic.ist_day(datetime.utcnow()))

    plan = logic.plan_run(
        rows,
        conditions=body.get("conditions") or [],
        action=action,
        amount=body.get("amount"),
        guardrails=await repository.load_guardrails(db),
        scope_campaign_ids=body.get("campaign_ids") or None,
        scope_ad_group_ids=body.get("ad_group_ids") or None,
        applied_today=applied_today,
        rule=rule,
        today_changes=today_changes,
    )

    return {
        "window": [window_start, window_end],
        "rule": rule,
        # Echoed so `/ads/apply` receives the rule's own action and amount from the plan the owner
        # approved, and can redo it on a bid that moved at Amazon (`logic.rebase_on_live`).
        "action": action,
        "amount": body.get("amount"),
        **plan,
    }


async def _preview_products(db, body, window_start: str, window_end: str):
    """The preview of a SKU rule: product ads instead of keywords, through the same `plan_run`.

    Every day of the window must be held in `ads_product_daily` (its own completeness, named in the
    refusal). A PAUSE is checked against the enabled ads of each ad group, from the cached list with
    our own later changes laid over it, so the last active SKU of a group is listed as skipped
    rather than offered. `/ads/apply` checks again on Amazon's live states.
    """
    completeness = await repository.product_range_completeness(db, window_start, window_end)
    rows = []
    if completeness["complete"]:
        rows = await repository.sum_product_daily(
            db, window_start, window_end,
            campaign_ids=body.get("campaign_ids") or None,
            ad_group_ids=body.get("ad_group_ids") or None,
        )
    if not rows:
        return JSONResponse(
            {"error": f"No product-ad data for {window_start}..{window_end}. "
                      f"{_gap_sentence(completeness)}",
             "completeness": completeness},
            status_code=400,
        )
    rows = await repository.attach_names(db, rows)

    action = body.get("action") or ""
    entity_ids = [r["entity_id"] for r in rows]
    rule = _rule_summary(body.get("conditions"), action, body.get("amount"),
                         level=logic.LEVEL_PRODUCT)
    enabled = None
    if logic.is_state_action(action) and str(body.get("amount") or "").upper() == logic.STATE_PAUSED:
        enabled = await repository.enabled_product_ads(db, {r["ad_group_id"] for r in rows})

    plan = logic.plan_run(
        rows,
        conditions=body.get("conditions") or [],
        action=action,
        amount=body.get("amount"),
        guardrails=await repository.load_guardrails(db),
        scope_campaign_ids=body.get("campaign_ids") or None,
        scope_ad_group_ids=body.get("ad_group_ids") or None,
        applied_today=await repository.last_applied_states(db, entity_ids),
        rule=rule,
        today_changes=await repository.changes_today(
            db, entity_ids, logic.ist_day(datetime.utcnow())),
        level=logic.LEVEL_PRODUCT,
        enabled_ads=enabled,
    )
    return {"window": [window_start, window_end], "rule": rule, "level": logic.LEVEL_PRODUCT,
            **plan}


@router.post("/suggested-bids")
async def suggested_bids(
    request: Request,
    grant=Depends(require_area(permissions.ADS)),
):
    """Amazon's suggested bid for the rows a preview is showing. `{"rows": [...]}`.

    **A SEPARATE endpoint from `/preview`, and deliberately so.** Putting it inside the preview would
    make every preview wait on N live Amazon calls before rendering anything — and a 1,005-row plan
    spans a few dozen ad groups. The preview is the safety mechanism for the only feature in this app
    that spends money, so it must not get slower, or fail, because a nice-to-have column is
    unavailable. The screen renders the table first and fills this column in when it arrives.

    It also keeps the tests honest: `ads_configured` is TRUE in this repo, so a fetch inside `/preview`
    would have every preview test authenticate against LWA and call Amazon for real.

    **Reads nothing and writes nothing.** No database, no ledger, no bid. A suggestion is context
    beside the bid and is never applied by a rule.
    """
    settings = get_settings()
    if not settings.ads_configured:
        return {"suggestions": {}, "error": "Advertising credentials are not configured."}

    try:
        body = await request.json()
    except Exception:                             # noqa: BLE001 - an empty body means no rows
        body = {}
    rows = (body or {}).get("rows") or []
    if not rows:
        return {"suggestions": {}}

    try:
        async with httpx.AsyncClient(timeout=settings.ads_timeout) as client:
            suggestions = await spapi_ads.fetch_bid_recommendations(client, rows)
    except Exception as exc:                      # noqa: BLE001 - context, never fatal
        logger.warning("ads: suggested bids unavailable: %s", exc)
        return {"suggestions": {}, "error": f"Amazon could not be asked: {exc}"}
    return {"suggestions": suggestions}


@router.get("/apply/progress/{progress_id}")
async def apply_progress(progress_id: str, grant=Depends(require_area(permissions.ADS))):
    """How far a running Apply has got: `{phase, label, done, total, percent, finished}`. Reads a
    dict in memory, never the database or Amazon, so it answers while the Apply is still running."""
    state = progress.get(progress_id)
    if state is None:
        return JSONResponse({"error": "No such run in progress."}, status_code=404)
    return state


@router.post("/apply")
async def apply(
    request: Request,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Send approved bid changes to Amazon. **The only route in this app that mutates the account.**

    The sequence is deliberate and each step exists because of a measured failure mode:

    1. **Validate against the guardrails FIRST**, before anything else — including before the
       credentials check. The order matters: a request that breaches the bid ceiling must be refused
       *for that reason*, not incidentally rejected by whatever check happens to run first. A test
       caught this the wrong way round, where an over-ceiling bid returned "credentials are not
       configured" and the ceiling was never consulted at all.
    2. **Re-read the LIVE bid AND state** for every row, in one call. The plan came from a report
       that may be hours old, so a bid edited in Seller Central since would otherwise be overwritten
       with a percentage of a number that no longer exists — and the `spTargeting` report carries no
       state column at all, so the plan cannot tell an enabled target from a paused one.
    3. **Drop rows whose bid has moved, and rows that are not ENABLED**, reporting both separately.
       Measured: 168 of 12,205 report rows are paused or archived, because Amazon reports whatever had
       activity in the window regardless of what it is now.
    4. **Write the ledger as `pending`, with `old_bid`, BEFORE sending.** A crash mid-run then
       leaves a knowable, reversible state.
    5. **Split by writer.** Keywords and targeting clauses are different endpoints; the report calls
       both ids `keywordId`, and a misroute returns 207 with the failure buried in an error array.
    6. **Record each row's own outcome.** 207 Multi-Status makes partial failure normal.
    """
    body = await request.json()
    approved = body.get("changes") or []
    if not approved:
        return JSONResponse({"error": "No changes were approved."}, status_code=400)

    guardrails = await repository.load_guardrails(db)

    # **Which KIND of run this is, taken from the ROWS rather than from a client field.**
    #
    # Reported from production as *"Row 47991646532520 has no usable bid"* on a pause: the screen posts
    # `{changes, rule}` and no `action`, so keying on `body["action"]` left `target_state` None, the
    # request looked like a bid run, and the bid-guardrail loop below refused every row for lacking a
    # bid. Every apply test had hand-built a payload that INCLUDED `action`, so they verified the
    # server contract without ever checking that the client honours it.
    #
    # `new_state` is already on every state change and is what `open_run` keys the ledger on, so this
    # is the same source of truth rather than a second one. Adding `action` to the request would also
    # have worked, and is worse: it leaves the one route that spends money trusting a client field it
    # does not need in order to know what it is doing.
    states = {str(c.get("new_state")).strip().upper() for c in approved if c.get("new_state")}
    bids = [c for c in approved if c.get("new_state") is None]

    # **Product ads (SKUs) and keywords never share a run**, and a product ad is never sent a bid —
    # it has none. Both refused before anything else, like the mixed bid/state payload below.
    products = [c for c in approved if c.get("writer") == logic.WRITER_PRODUCT_AD]
    if products and len(products) != len(approved):
        return JSONResponse(
            {"error": f"This request mixes {len(products)} SKU(s) with "
                      f"{len(approved) - len(products)} keyword or target row(s). One run acts on "
                      f"one kind of thing."},
            status_code=400,
        )
    if any(c.get("new_state") is None for c in products):
        return JSONResponse(
            {"error": "A product ad has no bid, so a SKU can only be turned off or on."},
            status_code=400,
        )

    # **A mixed payload is refused, never half-applied.** The writer picks its field per row, so a
    # batch holding both would silently send bids for some rows and states for others under a single
    # ledger run and a single undo.
    if states and bids:
        return JSONResponse(
            {"error": f"This request mixes two kinds of change: "
                      f"{len(approved) - len(bids)} row(s) set a state and {len(bids)} change a bid. "
                      f"One run is one kind of change."},
            status_code=400,
        )
    if len(states) > 1:
        return JSONResponse(
            {"error": f"This request sets more than one state ({', '.join(sorted(states))}). "
                      f"One run is one kind of change."},
            status_code=400,
        )

    # **The state is validated here too, not only in `plan_run`.** The client is not a trust boundary
    # and this is the only route in the app that spends money, so a request naming `ARCHIVED` must be
    # refused before any Amazon call rather than merely being absent from the screen. Archiving is
    # terminal at Amazon and has no undo — see `logic.WRITABLE_STATES`.
    #
    # An explicit `action` still wins where one is sent, so a hand-built request cannot smuggle a state
    # past the check by omitting it.
    action = body.get("action") or ""
    target_state = None
    if logic.is_state_action(action) or states:
        wanted = body.get("amount") if logic.is_state_action(action) else next(iter(states))
        problem = logic.state_error(wanted)
        if problem:
            return JSONResponse({"error": problem}, status_code=400)
        target_state = str(wanted).strip().upper()

    # Re-validate the approved rows against the guardrails, BEFORE the credentials check and before
    # any Amazon call. The preview already did this, but the browser sends the list back and a client
    # is not a trust boundary — a hand-edited request must not be able to exceed the ceiling, and it
    # must be told which limit it broke.
    # The row count first: it is the cheapest check, and a 600-row request should be refused for
    # being 600 rows rather than reported through whichever of its bids happens to be first.
    if len(approved) > guardrails["max_rows"]:
        return JSONResponse(
            {"error": f"{len(approved)} rows exceeds the {guardrails['max_rows']}-row limit."},
            status_code=400,
        )

    # **The bid ceiling and floor are checked only for a BID action.** They measure arithmetic a state
    # change does not do, and a row whose bid sits above the ceiling is still perfectly pausable —
    # indeed it is likelier to need it. Applying them here would refuse to turn off the most expensive
    # keywords in the account, which is the opposite of the point.
    for change in [] if target_state else approved:
        try:
            new_bid = float(change.get("new_bid"))
        except (TypeError, ValueError):
            return JSONResponse(
                {"error": f"Row {change.get('entity_id')} has no usable bid."}, status_code=400
            )
        if new_bid > guardrails["max_bid"]:
            return JSONResponse(
                {"error": f"A bid of {new_bid} exceeds the ceiling of {guardrails['max_bid']}."},
                status_code=400,
            )
        if new_bid < guardrails["min_bid"]:
            return JSONResponse(
                {"error": f"A bid of {new_bid} is below the floor of {guardrails['min_bid']}."},
                status_code=400,
            )

    # **The once-per-day guard, re-checked server-side.**
    #
    # The preview already leaves these rows unticked, but a preview can sit open while another run
    # happens and the browser sends the list back — a client is not a trust boundary, and this is the
    # only route in the app that spends money. Applying the same percentage to an already-moved bid
    # compounds it: measured, a -10% rule run twice is -19%.
    #
    # Reported like `moved` and `inactive` rather than silently dropped, and it costs no Amazon call —
    # the ledger already knows what we set today.
    # **A state run asks the STATE ledger, because the bid one cannot answer.**
    # `last_applied_bids` filters `new_bid IS NOT NULL`, so it is structurally blind to a pause —
    # reusing it here would leave this guard silently inert for the new action. What it prevents also
    # differs: a repeated pause is idempotent, but a pause/enable flip-flop inside one day ends
    # wherever the last run happened to land. See `repository.last_applied_states`.
    #
    # **Per RULE since 22 Oct 2026**: only a change made today by THIS rule (the same sentence the
    # preview returned) holds a row back. Another rule's change today does not — that is what the
    # owner asked for, and the preview has already shown it as a note on the row.
    rule_summary = body.get("rule") or "manual bid edit"
    repeated = []
    if approved:
        entity_ids = [str(c.get("entity_id")) for c in approved]
        today = await repository.changes_today(db, entity_ids, logic.ist_day(datetime.utcnow()))
        still = []
        for change in approved:
            same = [e for e in today.get(str(change.get("entity_id"))) or () if e["rule"] == rule_summary]
            if same:
                entry = same[-1]
                repeated.append({
                    **change,
                    "live_bid": entry.get("bid_to"),
                    "live_state": entry.get("state"),
                    "reason": (
                        f"this rule already {'turned it ' + str(entry.get('state') or '').lower() if target_state else 'changed it'} "
                        f"today at {_ist_hhmm(entry.get('at'))}, so it was already changed today "
                        f"by: {rule_summary}"
                    ),
                })
            else:
                still.append(change)
        approved = still

    if not approved:
        # Everything was refused. Reported as a normal response with the reasons rather than a 400:
        # nothing is wrong, the rows simply already moved today.
        return {
            "run_id": None, "applied": 0, "failed": 0, "pending": 0,
            "moved": [], "rebased": [], "inactive": [], "unchanged": [], "repeated": repeated,
            "last_active": [], "results": [],
        }

    # Only now: the request is well-formed and within every limit, so a missing credential is the
    # real obstacle rather than a coincidence.
    settings = get_settings()
    if not settings.ads_configured:
        return JSONResponse(
            {"error": "Advertising credentials are not configured."}, status_code=400
        )

    # The screen's progress bar (`progress.py`): an id it made up, polled while this request runs.
    progress.track(body.get("progress_id"))
    progress.phase("check", len(approved))
    try:
        async with httpx.AsyncClient(timeout=settings.ads_timeout) as client:
            # 1-3. The live re-read: ONE call that answers two questions.
            live = await spapi_ads.fetch_current_bids(client, approved)
            # `unchanged` is a THIRD reported bucket, not a silent drop. The standing rule in this
            # feature is excluded and NAMED: "12 were already paused" is information, where a count
            # quietly smaller than the table on screen reads as the rule not working.
            to_send, moved, inactive, unchanged, rebased = [], [], [], [], []
            for change in approved:
                identifier = str(change["entity_id"])
                current = live.get(identifier) or {}
                live_bid = current.get("bid")
                live_state = (current.get("state") or "").upper()
                expected = change.get("old_bid")

                if not current:
                    moved.append({**change, "live_bid": None,
                                  "reason": "Amazon no longer reports this row at all."})
                    continue

                # ── A state change: the live STATE is the precondition, and the live BID is not
                #    consulted at all ──
                #
                # Three of the four bid checks below encode arithmetic assumptions:
                #
                # * `live_state != ENABLED` is the "already paused" case for a pause, and is exactly
                #   INVERTED for an enable, which targets rows that are NOT enabled. Left as-is it
                #   would drop every row an enable was meant to act on and report a completely
                #   successful run of zero.
                # * `live_bid is None` cannot apply: a state write needs no bid.
                # * the bid-drift check cannot apply either. It exists because applying a stale
                #   PERCENTAGE produces a number nobody chose; a pause has no arithmetic and so no
                #   staleness. Refusing to turn off a money-losing keyword because a colleague nudged
                #   its bid would leave it running for the least relevant possible reason.
                if target_state is not None:
                    if live_state == target_state:
                        unchanged.append({
                            **change, "live_state": live_state,
                            "reason": f"it is already {live_state.lower()} at Amazon.",
                        })
                        continue
                    # `old_state` is a MEASUREMENT taken here, because the report carries no state
                    # column. It is what undo writes back, so a guess would hand undo a value Amazon
                    # never held.
                    to_send.append({**change, "old_state": live_state or None,
                                    "new_state": target_state})
                    continue

                # **Only ENABLED rows are written.** The `spTargeting` report has NO state column —
                # measured, none of its 15 columns carries one — so a plan built from it cannot tell
                # an enabled target from a paused one. Amazon reports whatever had activity in the
                # window, and 168 of 12,205 rows (1.4%) turn out to be PAUSED or ARCHIVED. Editing
                # the bid of something that is not serving does nothing useful and makes the run's
                # own count a lie.
                #
                # Checked here rather than at preview because this response carries the state
                # anyway: no extra request, and the state is exactly as fresh as the bid beside it.
                if live_state and live_state != "ENABLED":
                    inactive.append({**change, "live_state": live_state,
                                     "reason": f"it is {live_state.lower()} at Amazon, so it is not "
                                               f"serving and a bid change would do nothing."})
                    continue

                if live_bid is None:
                    moved.append({**change, "live_bid": None,
                                  "reason": "Amazon no longer reports a bid for this row."})
                    continue
                # **A moved bid is re-computed on its live value, not dropped** (11 Dec 2026, see
                # `logic.rebase_on_live`): the rule's own step is redone on what Amazon holds now, the
                # floor and ceiling run again on the new number, and the ledger's `old_bid` is the live
                # bid so undo restores it. Without a known bid action it is still skipped as moved.
                if expected is not None and round(float(expected), 2) != round(live_bid, 2):
                    row, reason = logic.rebase_on_live(change, live_bid, action=action,
                                                       amount=body.get("amount"),
                                                       guardrails=guardrails)
                    if row is None:
                        moved.append({**change, "live_bid": live_bid, "reason": reason})
                        continue
                    rebased.append(row)
                    to_send.append(row)
                    continue
                to_send.append(change)

            # **The last active SKU of an ad group is not turned off — checked again on LIVE states.**
            # The preview judged it on the morning's list; a SKU paused in Seller Central since would
            # otherwise let this run silence the group. `live` holds every ad of the affected groups,
            # because `fetch_current_bids` lists product ads by ad group.
            last_active = []
            if target_state == logic.STATE_PAUSED and products:
                enabled_by_group: dict[str, set[str]] = {}
                for ad_id, entry in live.items():
                    if entry.get("writer") == logic.WRITER_PRODUCT_AD:
                        group = enabled_by_group.setdefault(str(entry.get("ad_group_id") or ""), set())
                        if (entry.get("state") or "").upper() == logic.STATE_ENABLED:
                            group.add(str(ad_id))
                refused = logic.last_active_refusals(to_send, enabled_by_group)
                last_active = [{**c, "reason": logic.SKIP_LAST_ACTIVE}
                               for c in to_send if str(c["entity_id"]) in refused]
                to_send = [c for c in to_send if str(c["entity_id"]) not in refused]

            if not to_send:
                return {
                    "run_id": None, "applied": 0, "failed": 0, "pending": 0,
                    "moved": moved, "rebased": rebased, "inactive": inactive, "unchanged": unchanged,
                    "repeated": repeated, "last_active": last_active,
                    "note": "Nothing was sent: every approved row had either changed at Amazon, is "
                            "no longer active, or is already in the state the rule wanted.",
                }

            # 3. The ledger, before the wire. The window travels too, so the saved-rules panel can say
            # "ran today" for THIS time period only.
            run_id = await repository.open_run(db, to_send, rule_summary=rule_summary,
                                               rule_window=_window_key(body))

            # 4-5. Two endpoints, per-row outcomes.
            progress.phase("send", len(to_send))
            grouped = logic.split_by_writer(to_send)
            results: list[dict] = []
            for writer, rows in grouped.items():
                if rows:
                    results.extend(await spapi_ads.apply_changes(client, rows, writer=writer))

        progress.phase("record", 1)
        counts = await repository.record_results(db, run_id, results)
        # Stamp the saved rules this run came from, matched by the same sentence, so the panel can
        # say when each last ran. Never allowed to fail a run that has already reached Amazon.
        try:
            await repository.mark_rules_run(db, [
                r["id"] for r in await repository.load_rules(db)
                if _rule_summary(r["conditions"], r["action"], r["amount"],
                                 level=r.get("level") or logic.LEVEL_KEYWORD) == rule_summary])
        except Exception:  # noqa: BLE001 - bookkeeping only
            logger.warning("ads: could not stamp the saved rule's last run", exc_info=True)

    except AdsNotConfigured as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except AdsError as exc:
        logger.warning("ads apply failed: %s", exc)
        return JSONResponse({"error": str(exc)}, status_code=502)
    finally:
        progress.finish()

    logger.info("ads: run %s applied %s", run_id, counts)
    return {
        "run_id": run_id,
        **counts,
        "moved": moved,
        # Rows whose bid had changed at Amazon since the window was fetched, so the rule was redone on
        # the live bid (`logic.rebase_on_live`). Named so the screen can say which numbers moved.
        "rebased": rebased,
        # Rows refused because their bid already moved today. Named rather than dropped, and reported
        # apart from `moved`: "somebody changed this" and "we changed this an hour ago" are different
        # facts. Applying the same percentage again compounds it — a -10% rule twice is -19%.
        "repeated": repeated,
        # Rows skipped because they are paused or archived at Amazon. Reported separately from
        # `moved`: "someone changed the bid" and "this is not serving" are different facts and lead
        # to different actions.
        "inactive": inactive,
        # Rows that were ALREADY in the state the rule wanted, so nothing was sent for them. Its own
        # bucket rather than folded into `inactive`: "already paused" is the rule having nothing left
        # to do, where `inactive` means a bid change would have been pointless.
        "unchanged": unchanged,
        # SKUs NOT turned off because each was the last active product ad of its ad group at Amazon.
        "last_active": last_active,
        "results": results,
    }


@router.post("/undo/{run_id}")
async def undo(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Restore the bids a run changed. Itself a bulk write, recorded as a new run.

    **Only `applied` rows are reversed** — a failed row never changed at Amazon, so restoring
    `old_bid` over it would turn a refused edit into a real one in the opposite direction.
    """
    changes = await repository.build_undo(db, run_id)
    if not changes:
        return JSONResponse(
            {"error": "Nothing in that run can be undone — no row was successfully applied."},
            status_code=400,
        )

    settings = get_settings()
    if not settings.ads_configured:
        return JSONResponse({"error": "Advertising credentials are not configured."},
                            status_code=400)

    try:
        async with httpx.AsyncClient(timeout=settings.ads_timeout) as client:
            undo_run = await repository.open_run(
                db, changes, rule_summary=f"undo of run {run_id}", reverts_run_id=run_id,
            )
            # A negative a search-term rule added is REMOVED (SP only); everything else is a forward
            # write of the old value through the usual writer.
            negs = [c for c in changes if c.get("negate_undo")]
            grouped = logic.split_by_writer([c for c in changes if not c.get("negate_undo")])
            results: list[dict] = []
            for writer, rows in grouped.items():
                if rows:
                    results.extend(await spapi_ads.apply_changes(client, rows, writer=writer))
            by_writer: dict[str, list[str]] = {}
            for c in negs:
                by_writer.setdefault(c["writer"], []).append(str(c["entity_id"]))
            for writer, ids in by_writer.items():
                results.extend(await spapi_ads.delete_negatives(client, ids, writer=writer))

        counts = await repository.record_results(db, undo_run, results)
        # Only the rows Amazon actually restored. A partly-failed undo must leave the rest
        # `applied`, so a second attempt can still reach them.
        restored = [r["entity_id"] for r in results if r.get("ok")]
        await repository.mark_reverted(db, run_id, restored)

    except AdsError as exc:
        logger.warning("ads undo failed: %s", exc)
        return JSONResponse({"error": str(exc)}, status_code=502)

    return {"run_id": undo_run, "reverts": run_id, **counts}


@router.get("/bid-log")
async def bid_log(
    request: Request,
    search: str | None = None,
    start: str | None = None,
    end: str | None = None,
    status: str | None = None,
    ascending: bool = False,
    limit: int = 200,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Every individual bid change, searchable. The log beside the per-run history.

    Two different questions: `/ads/runs` answers "what did that run do", this answers **"what has
    happened to this keyword"** — and only the second needs the rows ungrouped. Both read the same
    `ads_mutation` rows, so there is no second source of truth.

    `ascending=true` reads the bid PATH forwards, which is how a compounding mistake becomes visible
    as a shape rather than as separate rows.

    Reads the ledger only — no Amazon call, and nothing is written.
    """
    try:
        log = await repository.load_bid_log(
            db, search=search, start=start, end=end, status=status,
            ascending=ascending, limit=limit, offset=offset,
        )
    except ValueError as exc:
        # The dates arrive from a query string, so a typo is a 400 with the reason rather than a 500.
        return JSONResponse({"error": f"Bad date: {exc}"}, status_code=400)
    # `retention_days` travels so the screen can say how far back the log goes rather than implying
    # for ever.
    return {**log, "retention_days": repository.MUTATION_RETENTION_DAYS}


@router.get("/bid-log.xlsx")
async def bid_log_xlsx(
    request: Request,
    search: str | None = None,
    start: str | None = None,
    end: str | None = None,
    status: str | None = None,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """The same rows as a spreadsheet — for reconciling against Seller Central, and for keeping a copy
    beyond the 12-month retention.

    Built through the same `load_bid_log` the screen uses, so the file cannot disagree with it.
    """
    try:
        log = await repository.load_bid_log(
            db, search=search, start=start, end=end, status=status, limit=5000,
        )
    except ValueError as exc:
        return JSONResponse({"error": f"Bad date: {exc}"}, status_code=400)

    rows = [
        [r["day"], (r["at"] or "")[11:19], r["text"], r["entity_id"], r["ad_product"], r["writer"],
         r["campaign_id"], r["old_bid"], r["new_bid"], r["status"], r["rule"], r["error"]]
        for r in log["rows"]
    ]
    # **`build_portfolio_xlsx`, NOT `build_simple_xlsx`.** The simple builder appends a totals row that
    # sums every trailing column with `int(...)`, and these trailing columns hold a status word, a rule
    # sentence and Amazon's error text — it would raise `ValueError`. Summing bids would be meaningless
    # anyway: a bid is a rate, not a quantity.
    stream = documents.build_portfolio_xlsx(
        "Ads bid changes",
        f"{log['total']} change(s)"
        + (f" matching {search!r}" if search else "")
        + f" · bids in Rs · kept {repository.MUTATION_RETENTION_DAYS} days",
        ["Day (IST)", "Time", "Keyword / target", "Id", "Product", "Endpoint", "Campaign",
         "Old bid", "New bid", "Status", "Rule", "Amazon's error"],
        rows,
        [12, 9, 30, 18, 9, 12, 14, 10, 10, 10, 40, 40],
    )
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="ads-bid-changes.xlsx"'},
    )


@router.get("/runs")
async def runs(
    limit: int = 25,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Recent runs with their counts — the history panel."""
    return {"runs": await repository.load_runs(db, limit=min(max(limit, 1), 100))}


@router.get("/runs/{run_id}")
async def run_detail(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Every row of one run, so a failure can be read rather than guessed at."""
    rows = await repository.load_run(db, run_id)
    if not rows:
        return JSONResponse({"error": "No such run."}, status_code=404)
    return {"run_id": run_id, "rows": rows, "count": len(rows)}


#: What each writer is, in the owner's words, for the run download.
WRITER_LABELS = {
    logic.WRITER_KEYWORD: "SP keyword", logic.WRITER_TARGET: "SP target",
    logic.WRITER_SB_KEYWORD: "SB keyword", logic.WRITER_SB_TARGET: "SB target",
    logic.WRITER_PRODUCT_AD: "SP product ad (SKU)",
}

#: A ledger status as the owner reads it.
STATUS_LABELS = {"applied": "applied", "failed": "refused by Amazon", "pending": "no answer from Amazon",
                 "reverted": "undone"}


def _change_words(row: dict) -> str:
    """One change in words: "bid ₹10.00 → ₹9.00", "turned OFF" or "added to the ad group (ON)"."""
    if row.get("action") == "create":
        return "added to the ad group (ON)"
    if row.get("new_state"):
        return logic.describe_change({"state": row["new_state"]})
    return logic.describe_change({"bid_from": row.get("old_bid"), "bid_to": row.get("new_bid")})


@router.get("/runs/{run_id}/download.xlsx")
async def run_xlsx(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Every change one run made, as a spreadsheet — the download beside Undo in Run history.

    Asked for as *"in the run report, besides undo tab can you give a download button in excel
    format to see the changes done"*. Read from the ledger only (`load_run`, the same rows the undo is
    built from), so the file is exactly what was sent and what Amazon answered for each row. Times are
    IST; campaign and ad group are NAMED, since the ledger keeps only their ids.
    """
    rows = await repository.load_run(db, run_id)
    if not rows:
        return JSONResponse({"error": "No such run."}, status_code=404)
    names = await repository.entity_names(
        db, [r["campaign_id"] for r in rows] + [r["ad_group_id"] for r in rows])
    when = ist.to_ist(datetime.fromisoformat(rows[0]["at"])) if rows[0]["at"] else None
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1

    sheet = [
        [names.get(r["campaign_id"]) or r["campaign_id"], names.get(r["ad_group_id"]) or r["ad_group_id"],
         r["text"], r["entity_id"], WRITER_LABELS.get(r["writer"], r["writer"]), _change_words(r),
         r["old_bid"], r["new_bid"], r["old_state"], r["new_state"],
         STATUS_LABELS.get(r["status"], r["status"]), r["error"]]
        for r in rows
    ]
    stream = documents.build_portfolio_xlsx(
        "Ads run",
        f"{when.strftime('%d %b %Y %H:%M') + ' IST' if when else ''} · {rows[0]['rule']} · "
        + ", ".join(f"{n} {STATUS_LABELS.get(k, k)}" for k, n in sorted(counts.items())),
        ["Campaign", "Ad group", "Keyword / target / SKU", "Id", "Type", "Change",
         "Old bid", "New bid", "Old state", "New state", "Result", "Amazon's error"],
        sheet,
        [26, 22, 32, 18, 18, 22, 10, 10, 11, 11, 16, 40],
    )
    stamp = when.strftime("%Y-%m-%d-%H%M") if when else run_id[:8]
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="ads-run-{stamp}.xlsx"'},
    )


# ─── Saved rules and guardrails ──────────────────────────────────────────────


@router.post("/rules")
async def save_rule(
    request: Request,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Save a rule by name. Validated on the way in, so an unusable rule cannot be stored."""
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "A rule needs a name."}, status_code=400)
    try:
        saved = await repository.save_rule(db, name, body)
    except repository.RuleNameTaken as exc:
        return JSONResponse({"error": str(exc), "taken": True}, status_code=409)
    except repository.RuleNotFound as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"saved": saved}


@router.delete("/rules/{name}")
async def delete_rule(
    name: str,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    if not await repository.delete_rule(db, name):
        return JSONResponse({"error": "No such rule."}, status_code=404)
    return {"deleted": name}


@router.get("/guardrails")
async def get_guardrails(
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """The limits, and what each one is for — shown in the settings panel."""
    return {
        "guardrails": await repository.load_guardrails(db),
        "defaults": dict(logic.DEFAULT_GUARDRAILS),
        "ranges": {k: list(v) for k, v in logic.GUARDRAIL_RANGES.items()},
        "help": {
            "max_bid": "No resulting bid may exceed this. Amazon accepted a Rs 1,000 bid in "
                       "testing on an account whose median is Rs 6.39, so this ceiling is the "
                       "only one that exists.",
            "min_bid": "Amazon refuses bids below the marketplace minimum. Holding our own floor "
                       "means those rows are excluded up front rather than failing after the run.",
            "max_change_pct": "The largest proportional move one run may make. Catches 10 typed "
                              "as 100.",
            "max_rows": "A run touching more than this needs narrowing first.",
        },
    }


@router.post("/guardrails")
async def set_guardrails(
    request: Request,
    db: AsyncSession = Depends(get_db),
    grant=Depends(require_area(permissions.ADS)),
):
    """Edit the limits, or reset to the measured defaults."""
    body = await request.json()
    if body.get("reset"):
        return {"guardrails": await repository.reset_guardrails(db), "status": "reset"}
    try:
        saved = await repository.save_guardrails(
            db, body.get("guardrails") or {},
            updated_by=getattr(getattr(request, "state", None), "username", "") or "",
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"guardrails": saved, "status": "saved"}
