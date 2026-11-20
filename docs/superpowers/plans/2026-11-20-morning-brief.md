# Morning brief Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A daily 07:00 IST briefing in a Claude chat that lists what needs action, what looks off and what is fine
across Amazon (sales, ASINs, FBA stock, inbound, Easy Ship, ads, returns, feedback, account health, listings),
Shiprocket and Shopify, with numbered suggested actions. Phase A runs on the Mac; Phase B moves collection onto
the EC2 Tracker.

**Architecture:** A new package `app/brief/` in the Tracker repo.
- Read-only **sources** each return one section dict.
- `collect.py` runs them in isolation into a dated snapshot.
- Pure `rules.py` turns the snapshot plus history into flags.
- A CLI writes the snapshot and flags to disk (Phase A). A scheduler job, page and token route serve them from the
  database (Phase B).
- A Claude scheduled task turns the flags into the briefing.

**Tech Stack:** Python 3.11, httpx, pydantic-settings, FastAPI, SQLAlchemy async + Alembic, APScheduler, pytest
(anyio). Built on the existing SP-API helpers `app.shipment.spapi._get/_post` and Ads helpers `app.ads.reports` and
`app.ads.spapi_ads`.

**Spec:** `docs/superpowers/specs/2026-11-20-morning-brief-design.md`

## Global Constraints

- **Read-only.** Sources may only GET data or create SP-API/Ads reports. No call that changes ads, prices,
  listings, shipments or orders.
- Never print, log or store a secret (tokens, passwords, client secrets) in snapshots, flags, briefs or test output.
- Dates are IST. Use `app.ist.today()`, `app.ist.yesterday()` and `app.ist.utc_instant()`; never `date.today()`.
- Rupee amounts use Indian grouping with no paise: `₹3,95,297`.
- Brief language is English. At most 10 "Needs action" items.
- A failed source is one line in the brief ("Ads: couldn't fetch, quota"), never a guess.
- Thresholds are module-level constants in `app/brief/rules.py`, named as listed in Task 2 and 3, so they can be
  tuned in one place.
- **Deferred from the spec:** the inbound "received count differs from shipped" check, which needs item-level
  inbound data. Add it after v1 if inbound problems turn out to matter.
- **Commits:** the worktree has many unrelated modified files. Only `git add` the exact paths each task lists, and
  never use `git add -A` or `git add .`.

## Review Focus

1. **One source fails** (quota, timeout, missing credentials). The rest still run, and the brief names the failed
   area in one line. Test: `test_collect_isolates_failing_source` (Task 7).
2. **First run, no history.** Rules that compare against history raise nothing, so there's no flood of "new"
   feedback or suppressed listings. Test: `test_no_history_no_new_flags` (Task 3).
3. **Zero baseline.** Same-weekday average 0 (new product, data gap) means no division error and no flag. Test:
   `test_sales_zero_baseline_no_flag` (Task 2).
4. **Product with zero 30-day sales.** Its cover is infinite, so no "low cover" flag; out of stock is flagged only
   with sales in the last 30 days. Test: `test_stock_no_sales_no_flag` (Task 3).
5. **Run twice in one day.** Today's snapshot is overwritten; history holds one entry per date. Test:
   `test_history_one_entry_per_day` (Task 7).

---

## Phase A: on the Mac

### Task 1: Mac environment and settings

**Files:**
- Modify: `app/config.py` (add fields to `Settings`)
- Test: `tests/test_brief_settings.py`

**Interfaces:**
- Produces: `Settings.shopify_shop: str = ""`, `shopify_client_id: str = ""`, `shopify_client_secret: str = ""`,
  `shiprocket_email: str = ""`, `shiprocket_password: str = ""`, `brief_api_token: str = ""`. Also properties
  `shopify_configured -> bool` and `shiprocket_configured -> bool` (true when every field of that pair or triple is
  non-empty).

- [ ] **Step 1:** `uv venv .venv --python 3.11 && uv pip install --python .venv/bin/python -r requirements.txt`.
  Expected: installs without error.
- [ ] **Step 2:** Baseline: `.venv/bin/python -m pytest tests/test_inventory.py tests/test_ist.py -q -p no:randomly`.
  Expected: all pass. If the suite fails on macOS for reasons outside this work, record them in the task notes and
  carry on.
- [ ] **Step 3:** Write the failing test `test_shopify_and_shiprocket_configured`. With env
  `SHOPIFY_SHOP=x.myshopify.com SHOPIFY_CLIENT_ID=a SHOPIFY_CLIENT_SECRET=b`, `Settings().shopify_configured is True`.
  With `SHOPIFY_CLIENT_SECRET` unset it is `False`. The same pattern holds for `SHIPROCKET_EMAIL` and
  `SHIPROCKET_PASSWORD`.
- [ ] **Step 4:** Run it. Expected: FAIL (`AttributeError`).
- [ ] **Step 5:** Add the fields and properties to `Settings`.
- [ ] **Step 6:** Run it. Expected: PASS.
- [ ] **Step 7:** Commit `app/config.py tests/test_brief_settings.py`: `feat(brief): settings for Shopify, Shiprocket and brief token`.

### Task 2: Flag model, formatting, and sales/ASIN/ads rules

**Files:**
- Create: `app/brief/__init__.py` (empty), `app/brief/rules.py`
- Test: `tests/test_brief_rules.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Flag: area: str; severity: Literal["action", "off", "fine"]; title: str; figure: str; compare: str; reason: str; action: str | None = None`, with `def to_dict(self) -> dict`.
  - `def format_inr(amount: float) -> str`.
  - `def sales_flags(section: dict) -> list[Flag]`.
  - `def asin_flags(section: dict) -> list[Flag]`.
  - `def ads_flags(section: dict) -> list[Flag]`.
- Section shapes (inputs; the sources in Tasks 4–6 must produce exactly these):
  - `sales`: `{"days": [{"date": "YYYY-MM-DD", "revenue": float, "units": int, "orders": int}, ...]}`. 29 days ending
    yesterday, ascending.
  - `asins`: `{"units": {asin: {"YYYY-MM-DD": int}}, "titles": {asin: str}, "traffic": {asin: {"sessions_y": int, "sessions_7d_avg": float, "cvr_y": float, "cvr_7d": float}}}`.
    `units` covers 30 days ending yesterday.
  - `ads`: `{"campaigns": [{"id": str, "name": str, "type": "SP"|"SB", "daily_budget": float|None, "days": {"YYYY-MM-DD": {"cost": float, "sales": float}}}]}`.
    `days` covers 8 days ending yesterday.
- Constants:
  - `SALES_DROP = 0.25`, `SALES_SPIKE = 0.40`
  - `TOP_N = 20`, `ASIN_ACTIVE_DAYS = 5`, `TRAFFIC_DROP = 0.30`
  - `ADS_WASTE_SPEND = 500`, `ADS_MIN_ROAS = 1.5`, `ADS_SPEND_JUMP = 0.50`, `ADS_CAPPED_SHARE = 0.95`,
    `ADS_CAPPED_ROAS = 4.0`

- [ ] **Step 1: Write the failing tests** in `tests/test_brief_rules.py`:
  - `test_format_inr`:
    - `format_inr(395297) == "₹3,95,297"`
    - `format_inr(12908.51) == "₹12,909"`
    - `format_inr(999) == "₹999"`
    - `format_inr(0) == "₹0"`
    - `format_inr(-1500) == "-₹1,500"`
  - `test_sales_drop_flags_off`:
    - Setup: yesterday is a Thursday with revenue 20000; the 4 previous Thursdays are 30000 each.
    - Expect exactly one `Flag` with `area == "sales"` and `severity == "off"`.
    - `figure` contains `"₹20,000"`, `compare` contains `"₹30,000"`, and `reason` contains `"33%"`.
  - `test_sales_normal_is_fine`: revenue 29000 against an average of 30000 gives one flag with `severity == "fine"`.
  - `test_sales_zero_baseline_no_flag`: all previous Thursdays at 0 and yesterday 5000 gives a `fine` flag, with no
    exception.
  - `test_asin_stopped_selling_is_action`:
    - Setup: an ASIN in the top 20 by 30-day units, with units on 6 of the 7 days before yesterday and 0 yesterday.
    - Expect a `severity == "action"` flag whose title includes that ASIN's title.
  - `test_asin_traffic_drop_is_off`: `sessions_y=60` against `sessions_7d_avg=100` gives an `off` flag.
  - `test_ads_waste_campaign_is_action`:
    - Setup: a campaign with 7-day cost 650 and sales 0.
    - Expect an `action` flag; `action` mentions pausing or reviewing it; `figure` contains `"₹650"`.
  - `test_ads_low_account_roas_is_action`: yesterday's total cost 11846 and sales 12908 (ROAS 1.09) gives an
    `action` flag with `"1.09"` in `figure`.
  - `test_ads_capped_high_roas_is_off`: `daily_budget=1000`, yesterday's cost 980 and sales 5000 give an `off` flag
    whose `action` suggests raising the budget.
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_brief_rules.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement the dataclass, `format_inr` and the three rule functions.
  - The same-weekday baseline is the mean revenue of the dates 7, 14, 21 and 28 days before yesterday that are
    present.
  - Change is `(y - base) / base`.
  - Each function returns one `fine` flag when nothing fires and the data is present.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit `app/brief/__init__.py app/brief/rules.py tests/test_brief_rules.py`: `feat(brief): flag model and sales, ASIN and ads rules`.

### Task 3: Operations rules and `evaluate`

**Files:**
- Modify: `app/brief/rules.py`
- Test: `tests/test_brief_rules_ops.py`

**Interfaces:**
- Consumes: `Flag` and `format_inr` (Task 2).
- Produces:
  - `stock_flags`, `inbound_flags`, `easy_ship_flags`, `returns_flags`, `feedback_flags`, `health_flags`,
    `listings_flags`, `shiprocket_flags` and `shopify_flags`, each with the signature
    `(section: dict, history: list[dict]) -> list[Flag]`.
  - `def evaluate(snapshot: dict, history: list[dict]) -> list[Flag]`. Areas are taken in the order
    `sales, asins, stock, inbound, easy_ship, ads, returns, feedback, health, listings, shiprocket, shopify`. Output
    is sorted with severity `action`, then `off`, then `fine`, keeping area order within each severity.
    - A section with `"error"` yields one `off` flag: title `"<Area>: couldn't fetch"`, with the error as `reason`.
    - A section that is missing is skipped.
  - `history` is earlier snapshots, newest first; each is `{"date", "sections"}`.
- Section shapes:
  - `stock`: `{"skus": [{"sku", "asin", "title", "fulfillable": int, "inbound": int, "units_30d": int}]}`.
  - `inbound`: `{"shipments": [{"id", "name", "status"}]}`.
  - `easy_ship`: `{"orders": [{"id", "latest_ship_date_utc": iso, "status"}], "now_utc": iso}`.
  - `returns`: `{"rows": [{"asin", "title", "qty": int, "reason"}], "units_7d": {asin: int}}`.
  - `feedback`: `{"rows": [{"order_id", "date": "YYYY-MM-DD", "rating": int, "comment"}]}`.
  - `health`: `{"odr": float|None, "late_shipment": float|None, "cancellation": float|None, "valid_tracking": float|None, "violations": {name: int}}`.
    Rates are fractions: 0.008 means 0.8%.
  - `listings`: `{"suppressed": [{"sku", "asin", "reason"}]}`.
  - `shiprocket`: `{"unassigned_24h": [order_id], "pickup_pending_48h": [order_id], "ndr_open": int, "rto_y": int, "rto_7d_avg": float}`.
  - `shopify`: `{"days": [{"date", "revenue"}] (8 days), "oos_with_sales": [{"title", "units_30d"}]}`.
- Constants:
  - `COVER_ACTION_DAYS = 14`, `COVER_WATCH_DAYS = 21`, `COVER_EXCESS_DAYS = 120`
  - `INBOUND_STUCK_DAYS = 10`
  - `BACKLOG_JUMP = 1.5`
  - `RETURNS_QTY = 3`, `RETURNS_RATE = 0.08`, `RETURNS_BAD_REASONS = ("DEFECTIVE", "NOT_AS_DESCRIBED", "DAMAGED_BY_FC", "QUALITY_UNACCEPTABLE")`
  - `ODR_MAX = 0.008`, `LATE_MAX = 0.03`, `CANCEL_MAX = 0.02`, `VTR_MIN = 0.97`
  - `SHOPIFY_DROP = 0.30`
  - `FEEDBACK_FIRST_RUN_DAYS = 2`

- [ ] **Step 1: Write the failing tests:**
  - `test_stock_low_cover_is_action`:
    - Setup: fulfillable 40, inbound 0, `units_30d=150` (cover 8 days).
    - Expect an `action` flag; `figure` contains `"8 days"`.
  - `test_stock_with_inbound_ok`: fulfillable 40, inbound 400, `units_30d=150` (88 days) gives no stock action.
  - `test_stock_out_with_sales_is_action`: fulfillable 0, inbound 0, `units_30d=12` gives an `action` flag whose
    title contains `"out of stock"`.
  - `test_stock_no_sales_no_flag`: fulfillable 0, `units_30d=0` gives no `action` or `off` flag for that SKU.
  - `test_inbound_error_is_action`: a shipment with `status == "ERROR"` gives an `action` flag.
  - `test_inbound_stuck_shipped`:
    - Setup: a shipment in status `SHIPPED` in today's section and in history snapshots dated 11, 10 … 1 days ago.
    - Expect an `action` flag; title contains `"11 days"`.
  - `test_easy_ship_overdue_is_action`:
    - Setup: 2 orders whose `latest_ship_date_utc` is before `now_utc`, and 1 due later.
    - Expect an `action` flag with `"2"` in `figure`.
  - `test_returns_rate_is_action`: an ASIN with `qty` totalling 3 against `units_7d` of 20 gives an `action` flag.
  - `test_feedback_new_negative_is_action`:
    - Setup: history holds order `A` with rating 1; today's rows hold `A` (1★) and `B` (2★, dated yesterday).
    - Expect exactly one `action` flag, naming `B`.
  - `test_no_history_no_new_flags`:
    - Setup: `history=[]`; feedback rows with 1★ dated 10 days ago and 1★ dated yesterday; 2 suppressed listings.
    - Expect: feedback flags only the yesterday row; listings flags all suppressed rows as one `action` flag with
      `"2"` in `figure`. Listings has no "new" logic.
  - `test_returns_bad_reason_is_off`: one return with reason `DEFECTIVE` (qty 1, `units_7d` 50) gives an `off`
    flag naming the ASIN.
  - `test_health_odr_breach_is_action`: `odr=0.009` gives an `action` flag; `odr=0.004` gives no action.
  - `test_shiprocket_unassigned_is_action`: `unassigned_24h=["5066", "5078"]` gives an `action` flag with `"2"` in
    `figure`.
  - `test_evaluate_orders_and_errors`:
    - Setup: a snapshot where `ads` is `{"error": "quota"}` and sales is normal.
    - Expect: the first flags are actions (if any), then an `off` flag titled `"Ads: couldn't fetch"`; all `fine`
      flags come last.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/test_brief_rules_ops.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement the functions.
  - Cover is `(fulfillable + inbound) / (units_30d / 30)`, rounded down to whole days.
  - "Stuck" age is the number of consecutive history days, back from today, on which the same shipment id had
    status `SHIPPED`, plus 1 for today.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit `app/brief/rules.py tests/test_brief_rules_ops.py`: `feat(brief): stock, inbound, Easy Ship, returns, feedback, health, listings, Shiprocket and Shopify rules`.

### Task 4: SP-API report helper and Amazon sources

**Files:**
- Create: `app/brief/sp_reports.py` and `app/brief/sources/__init__.py`, `app/brief/sources/amazon.py`
- Test: `tests/test_brief_amazon.py` (fixtures inline as dicts and TSV strings)

**Interfaces:**
- Consumes: `app.shipment.spapi._get`, `_post`; `app.repeat.fetch._patient`, `POLL_INTERVAL`, `POLL_MAX`;
  `app.inventory.fetch.fetch_summaries`; `app.orders.spapi_orders.fetch_easy_ship_orders`.
- Produces:
  - `async def fetch_report(report_type: str, start: date, end: date, *, client, options: dict | None = None, fmt: Literal["tsv", "json"] = "tsv", sleep=asyncio.sleep) -> list[dict] | dict`.
    Same create → poll → download flow as `app.repeat.fetch.fetch_rows`, generalised to any report type and
    format.
  - In `app/brief/sources/amazon.py`, each an `async def ...(*, client, today: date, sleep=asyncio.sleep) -> dict`
    returning exactly the Task 2/3 section shape:
    - `sales` uses `GET /sales/v1/orderMetrics` with granularity Day, the 29-day interval ending yesterday in IST
      (`+05:30` offsets), and `granularityTimeZone=Asia/Kolkata`.
    - `asins` uses `GET_FLAT_FILE_ALL_ORDERS_DATA_BY_ORDER_DATE_GENERAL` for 30 days (units per ASIN per IST
      `purchase-date`, excluding `order-status == "Cancelled"`). It also uses two `GET_SALES_AND_TRAFFIC_REPORT`s,
      with `options={"asinGranularity": "CHILD", "dateGranularity": "DAY"}` and `fmt="json"`, one for yesterday and
      one for the 7 days before it, giving sessions and unit session percentage per child ASIN.
    - `stock` uses `fetch_summaries()` for fulfillable and the inbound total (working + shipped + receiving), and
      `units_30d` from the same orders report as `asins` (pass the rows in; don't download them twice).
    - `inbound` uses `GET /fba/inbound/v0/shipments` with `QueryType=SHIPMENT` and
      `ShipmentStatusList=WORKING,SHIPPED,RECEIVING,IN_TRANSIT,DELIVERED,CHECKED_IN,ERROR`, keeping
      `ShipmentId`, `ShipmentName` and `ShipmentStatus`.
    - `easy_ship` uses `fetch_easy_ship_orders()` and keeps `amazon_order_id`, `latest_ship_date_utc` and `status`.
    - `returns` uses `GET_FBA_FULFILLMENT_CUSTOMER_RETURNS_DATA` for the last 7 days, plus `units_7d` from the
      orders rows.
    - `feedback` uses `GET_SELLER_FEEDBACK_DATA` for the last 30 days.
    - `health` uses `GET_V2_SELLER_PERFORMANCE_REPORT` with `fmt="json"`. Read ODR (the MFN and AFN rates, take the
      max), late shipment, pre-fulfilment cancellation, valid tracking, and every `*Violations*`/policy count. Use
      tolerant `.get` chains, and set `None` when a field is absent.
    - `listings` uses `GET_MERCHANTS_LISTINGS_FYP_REPORT`.

- [ ] **Step 1: Write the failing tests.** Each passes fakes for `_get` and `_post` via `monkeypatch` on
  `app.brief.sp_reports.spapi`:
  - `test_fetch_report_tsv`: the create returns `reportId`, the poll returns `DONE` with a document, and the
    download returns a gzip TSV `"asin\tqty\nB01\t2\n"`. Expect `[{"asin": "B01", "qty": "2"}]`.
  - `test_fetch_report_fatal_raises`: a poll result of `FATAL` raises `ReportFailed`.
  - `test_sales_section_shape`: an orderMetrics payload with 29 entries gives `len(days) == 29`, an ascending
    first date, and floats for `revenue`.
  - `test_asins_units_by_day_excludes_cancelled`: an orders TSV with 2 lines for B01 on the same day (qty 1 and 2)
    and 1 cancelled line gives `units["B01"][day] == 3`.
  - `test_health_tolerates_missing_fields`: a JSON with only ODR gives `late_shipment is None` and no exception.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/test_brief_amazon.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `fetch_report` and the source functions.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit `app/brief/sp_reports.py app/brief/sources/__init__.py app/brief/sources/amazon.py tests/test_brief_amazon.py`: `feat(brief): read-only Amazon sources`.

### Task 5: Ads source

**Files:**
- Create: `app/brief/sources/ads.py`
- Test: `tests/test_brief_ads.py`

**Interfaces:**
- Consumes: `app.ads.reports.fetch_targeting(start, end, daily=True, ad_product="sp"|"sb", sleep=...)` (SP rows
  carry `campaignId`, `campaignName`, `date`, `cost`, `sales7d`; SB rows carry `sales`).
  `app.ads.spapi_ads.fetch_campaigns(client)` and `fetch_sb_campaigns(client)` provide budgets.
- Produces: `async def ads(*, today: date, sleep=asyncio.sleep) -> dict` in the `ads` shape from Task 2.

- [ ] **Step 1:** Write the failing test `test_ads_sums_by_campaign_and_day`.
  - Setup: monkeypatch `fetch_targeting` to return 3 SP rows (two for campaign `C1` on the same date with cost 100
    and 50 and `sales7d` 300 and 0, one for `C2`) and 1 SB row.
  - Expect: `C1.days[d] == {"cost": 150.0, "sales": 300.0}`, `type == "SP"`, and the SB campaign present with
    `type == "SB"`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. The window is the 8 days ending yesterday.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit `app/brief/sources/ads.py tests/test_brief_ads.py`: `feat(brief): ads source`.

### Task 6: Shiprocket and Shopify sources

**Files:**
- Create: `app/brief/sources/shiprocket.py`, `app/brief/sources/shopify.py`
- Test: `tests/test_brief_partners.py`

**Interfaces:**
- Consumes: `Settings.shiprocket_*`, `Settings.shopify_*` (Task 1).
- Produces:
  - `async def shiprocket(*, client: httpx.AsyncClient, now_utc: datetime) -> dict`. It logs in with
    `POST https://apiv2.shiprocket.in/v1/external/auth/login`, then reads orders with
    `GET /v1/external/orders?per_page=100` (pages until older than 8 days) and NDRs with `GET /v1/external/ndr/all`.
    - Unassigned means status `NEW` with no AWB, created over 24 h ago.
    - Pickup pending means status in `{"PICKUP SCHEDULED", "READY TO SHIP", "PICKUP QUEUED"}`, for over 48 h since
      the AWB was assigned (created if absent).
    - RTO counts are statuses starting with `RTO`, by the IST date of last update.
  - `async def shopify(*, client: httpx.AsyncClient, today: date) -> dict`. Its token is
    `POST https://{shop}/admin/oauth/access_token` with `grant_type=client_credentials`. Data comes from
    `POST https://{shop}/admin/api/2025-07/graphql.json`:
    - orders for 30 days, giving the IST daily revenue (`totalPriceSet.shopMoney.amount`, non-cancelled) and units
      per product;
    - products whose variants all have `inventoryQuantity <= 0`, then intersected with the products that sold units.
  - Both raise `RuntimeError("not configured")` when `shiprocket_configured` or `shopify_configured` is false.
- [ ] **Step 1: Write the failing tests** with `httpx.MockTransport`:
  - `test_shiprocket_unassigned_and_pickup`:
    - Setup: one `NEW` order with no AWB created 30 h ago; one `NEW` created 2 h ago; one `READY TO SHIP` created
      60 h ago.
    - Expect: `unassigned_24h == [id1]`, `pickup_pending_48h == [id3]`.
  - `test_shopify_daily_revenue_and_oos`: two orders yesterday (499 and 799) give yesterday's revenue `1298.0`. A
    product with inventory 0 and 5 units sold appears in `oos_with_sales`.
  - `test_partners_not_configured_raise`: empty settings raise `RuntimeError` for both.
  - `test_no_secrets_in_sections`: with the password `"s3cret-pw"` set, the shiprocket section's `json.dumps` does
    not contain `"s3cret-pw"`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit `app/brief/sources/shiprocket.py app/brief/sources/shopify.py tests/test_brief_partners.py`: `feat(brief): Shiprocket and Shopify sources`.

### Task 7: Collector, history and CLI

**Files:**
- Create: `app/brief/collect.py`, `app/brief/history.py`, `app/brief/__main__.py`
- Test: `tests/test_brief_collect.py`

**Interfaces:**
- Consumes: all sources (Tasks 4–6) and `rules.evaluate` (Task 3).
- Produces:
  - `async def collect(today: date, *, sources: dict[str, Callable[[], Awaitable[dict]]] | None = None) -> dict`.
    - Returns `{"date": today.isoformat(), "sections": {area: section | {"error": str}}}`.
    - Each source runs in its own `try`, with a per-source timeout `SOURCE_TIMEOUT = 900` seconds. The error string
      is the exception class plus its first 200 characters, with secrets never included.
    - Default `sources` builds the live set. Amazon sources share one `httpx.AsyncClient`, and the orders report is
      downloaded once and shared by `asins`, `stock` and `returns`.
  - `history.py`:
    - `def save(dirpath: Path, snapshot: dict, flags: list[dict]) -> None` writes
      `snapshot-YYYY-MM-DD.json` and `flags-YYYY-MM-DD.json`, overwriting the same date, and deletes snapshot and
      flag files older than 35 days.
    - `def load_history(dirpath: Path, before: date, days: int = 35) -> list[dict]` returns the snapshots, newest
      first, strictly before `before`.
  - CLI `python -m app.brief --out DIR [--env-file PATH ...] [--only AREA,AREA]`:
    - loads each env file with `python-dotenv`, without overriding variables already set, before `get_settings()`
      is first called;
    - runs `collect`, loads history, runs `evaluate`, saves, and prints one summary line per area
      (`area: ok|error`). It never prints values from the env files.
    - Exit code is 0 even when sources fail; 2 only if every source failed.
- [ ] **Step 1: Write the failing tests:**
  - `test_collect_isolates_failing_source`: with sources `{"sales": ok, "ads": raises RuntimeError("quota")}`, the
    result's `sections["ads"] == {"error": "RuntimeError: quota"}` and `sections["sales"]` is the ok dict.
  - `test_history_one_entry_per_day`: `save` twice for the same date with different data leaves one snapshot file
    holding the second data.
  - `test_history_prunes_old`: a file dated 40 days ago is deleted on `save`.
  - `test_load_history_order`: dates `d-1` and `d-3` come back newest first, and `d` itself is excluded.
  - `test_cli_does_not_print_env_values`: an env file with `SHIPROCKET_PASSWORD=zz-secret-zz` and sources patched to
    fakes; captured stdout has no `zz-secret-zz`.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/test_brief_collect.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. Add `python-dotenv` to `requirements.txt` only if it isn't already installed via
  pydantic-settings.
- [ ] **Step 4:** Run, then run the whole brief suite: `.venv/bin/python -m pytest tests/test_brief_*.py -q`.
  Expected: PASS.
- [ ] **Step 5:** Commit `app/brief/collect.py app/brief/history.py app/brief/__main__.py tests/test_brief_collect.py` (plus `requirements.txt` if changed): `feat(brief): collector, history and CLI`.

### Task 8: Live run on the Mac and the scheduled task

**Files:**
- Create: `scripts/morning_brief.sh` (runs the CLI with the four env files, output dir `~/Downloads/Claude/Morning brief/data`)
- Create: `~/Downloads/Claude/Morning brief/HANDOFF.md`
- Modify: `HANDOFF.md` (one section: what the brief is, where files are, how to tune thresholds)

**Interfaces:**
- Consumes: the CLI (Task 7).
- Env files, in order: the Tracker `.env` (SP-API and Ads), `~/Downloads/Claude/Mithila Shopify Reports/shopify.env`
  (map `SHOP`, `CLIENT_ID` and `CLIENT_SECRET` to `SHOPIFY_*` in the script by exporting the renamed variables), and
  `~/Downloads/Claude/GENERAL/creator-tracker/.env` (`SHIPROCKET_EMAIL` and `SHIPROCKET_PASSWORD`).

- [ ] **Step 1:** Write `scripts/morning_brief.sh`. It does `cd` to the worktree, renames the Shopify variables, and
  runs `.venv/bin/python -m app.brief --out ... --env-file ...`. Strip CR characters when reading the env files
  (they're CRLF).
- [ ] **Step 2:** Live run: `bash scripts/morning_brief.sh`. Expected: one `ok` line per area. Any `error` line is
  fixed, or recorded as a known gap, before moving on. Check that the flags file reads sensibly against Seller
  Central for today (spot-check sales, unshipped count and ad spend).
- [ ] **Step 3:** Ask the user before creating the scheduled task: "Morning brief", cron `0 7 * * *`,
  `notifyOnCompletion: true`. The prompt is self-contained:
  1. Run `bash "<worktree>/scripts/morning_brief.sh"`.
  2. Read today's `flags-*.json` and `snapshot-*.json`.
  3. Write the brief in English under **Needs action today** (numbered, at most 10), **Looks off** and
     **All fine**. Each item gives the figure, the comparison and the reason.
  4. Save it as `~/Downloads/Claude/Morning brief/YYYY-MM-DD.md`.
  5. End with: "Reply with the numbers to act on."
  6. Never take an action unprompted; ask before anything that spends money, changes prices or creates shipments.
  7. Never print secrets.
- [ ] **Step 4:** Trigger the task once manually (`run_scheduled_task`) and check the briefing in the app.
- [ ] **Step 5:** Commit `scripts/morning_brief.sh HANDOFF.md docs/superpowers/specs/2026-11-20-morning-brief-design.md docs/superpowers/plans/2026-11-20-morning-brief.md`: `feat(brief): Mac runner and docs`.

---

## Phase B: on EC2

### Task 9: Snapshot table

**Files:**
- Modify: `app/models.py` (add `BriefSnapshot`)
- Create: `alembic/versions/<rev>_brief_snapshot.py` (down_revision = the current head from `alembic heads`)
- Create: `app/brief/repository.py`
- Test: `tests/test_brief_repository.py`

**Interfaces:**
- Produces:
  - `class BriefSnapshot(Base)` with `__tablename__ = "brief_snapshot"`, `day: str` (primary key, `YYYY-MM-DD`),
    `snapshot: str` (JSON text), `flags: str` (JSON text) and `created_at: datetime`.
  - In `repository.py`:
    - `async def save(db, day: str, snapshot: dict, flags: list[dict]) -> None` (upsert)
    - `async def get(db, day: str) -> dict | None`, returning `{"day", "snapshot", "flags"}`
    - `async def history(db, before: str, days: int = 35) -> list[dict]` (snapshots, newest first)
    - `async def prune(db, keep_days: int = 90) -> int`
- [ ] **Step 1: Write the failing tests** (with the `db` fixture):
  - `test_save_upserts_same_day`: saving twice gives one row holding the second flags.
  - `test_history_newest_first_excludes_day`
  - `test_prune_keeps_90_days`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. Generate the migration with `alembic revision -m "brief snapshot"` and write the
  `create_table`/`drop_table` by hand.
- [ ] **Step 4:** Run the tests, then `alembic upgrade head` on a copy of `tracker.db`. Expected: PASS, and the
  table exists.
- [ ] **Step 5:** Commit the model, migration, repository and test: `feat(brief): brief_snapshot table`.

### Task 10: Scheduler job at 06:30 IST

**Files:**
- Modify: `app/scheduler.py` (add `MORNING_BRIEF_IST = (6, 30)`, `scheduled_morning_brief()`, and the job
  `id="morning_brief"` beside `fba_inventory_refresh`, using the same `ist.utc_hhmm` and
  `max_instances=1, coalesce=True` pattern)
- Modify: `app/brief/collect.py` (an optional `db_factory` argument: when given, history comes from
  `repository.history` and the result is saved with `repository.save`)
- Test: `tests/test_brief_scheduler.py`

**Interfaces:**
- Consumes: `collect`, `rules.evaluate`, `repository.save` and `repository.history`.
- Produces: `async def run_and_store(db_factory, today: date, *, sources=None) -> list[dict]` in `collect.py`.
- [ ] **Step 1: Write the failing tests:**
  - `test_morning_brief_job_registered_at_0100_utc`: after scheduler setup, job `morning_brief` has a CronTrigger at
    hour 1, minute 0 UTC.
  - `test_run_and_store_saves_flags`: with fake sources, `run_and_store` writes one row for today, and
    `repository.get` returns flags.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/test_brief_scheduler.py tests/test_brief_repository.py -q`.
  Expected: PASS.
- [ ] **Step 5:** Commit: `feat(brief): 06:30 IST morning brief job`.

### Task 11: Morning brief page and token route

**Files:**
- Create: `app/routers/brief.py`, `templates/brief.html`
- Modify: `app/main.py` (include router), the nav partial used by other admin pages (add "Morning brief")
- Modify: `tests/test_unauthenticated_access.py` (declare the token route as an exemption with its reason)
- Test: `tests/test_brief_routes.py`

**Interfaces:**
- Consumes: `repository.get`.
- Produces:
  - `GET /brief?day=YYYY-MM-DD` (admin login, same dependency as other admin pages; default today) renders the
    three sections.
  - `GET /brief/api/{day}` requires header `X-Brief-Token` equal to `Settings.brief_api_token`. It compares with
    `hmac.compare_digest`, returns 404 when the token setting is empty (so the route is off by default), 401 on a
    wrong token, and otherwise returns `{"day", "flags", "snapshot"}`.
- [ ] **Step 1: Write the failing tests:**
  - `test_brief_page_requires_login`: signed out, `/brief` redirects to `/login`.
  - `test_brief_page_shows_sections`: signed in with a saved row, the page has "Needs action today", "Looks off"
    and "All fine", and a flag's title.
  - `test_brief_api_token`:
    - with no token setting: 404;
    - with a token set and a wrong header: 401;
    - with the right header: 200 and the JSON has `flags`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. Add the exemption line to `tests/test_unauthenticated_access.py` with the reason
  "token-authenticated, 404 unless BRIEF_API_TOKEN is set".
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/test_brief_routes.py tests/test_unauthenticated_access.py -q`.
  Expected: PASS.
- [ ] **Step 5:** Commit: `feat(brief): Morning brief page and token route`.

### Task 12: Deploy and switch the scheduled task

- [ ] **Step 1:** Run the full suite: `.venv/bin/python -m pytest -q`. Expected: only failures already recorded in
  Task 1.
- [ ] **Step 2:** **Ask the user before deploying**, because this changes the live app. Then follow `DEPLOY.md`.
  Add `SHOPIFY_*`, `SHIPROCKET_*` and a new random `BRIEF_API_TOKEN` to the EC2 `.env`, run the migration, and
  restart.
- [ ] **Step 3:** The next morning, check that `/brief` shows today's flags, generated at about 06:30 IST.
- [ ] **Step 4:** The Tracker is served over plain HTTP, so the token travels unencrypted. Before switching,
  either put the route behind HTTPS or have the task read the data over the SSH access `deploy/update-ec2.sh`
  already uses. Pick whichever the box supports, and record the choice in `HANDOFF.md`.
- [ ] **Step 5:** Update the scheduled task prompt so it fetches
  `http://13.233.144.148/brief/api/<today>` with the token (read from a local file
  `~/Downloads/Claude/Morning brief/.token`), and falls back to `scripts/morning_brief.sh` if the call fails.
- [ ] **Step 6:** Update `HANDOFF.md` and the Morning brief `HANDOFF.md`, then commit `HANDOFF.md`:
  `docs(brief): Phase B live`.
