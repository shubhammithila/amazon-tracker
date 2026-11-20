# Morning brief: design (20 Nov 2026)

## Why

Every morning Shubham clicks through his Seller Central bookmarks (home page, STEP, inventory, orders, ads,
returns, feedback, search queries), Shiprocket and Shopify to see what changed and what needs doing. The goal is
to replace that with one summary in a Claude chat when he wakes up: what needs action, what looks off, and
suggested actions he can approve by replying. The time saved goes to bigger work.

## Goals

- One briefing in a Claude chat around **7:00 IST** every day, readable in about 2 minutes.
- Three sections, in this order:
  1. **Needs action today**: numbered suggested actions.
  2. **Looks off**: anomalies worth watching, with the number and its usual level.
  3. **All fine**: one line per area.
- Each item gives the figure, the comparison (yesterday, same weekday over the last 4 weeks, or 7-day average)
  and the reason it was flagged.
- He replies "do 2 and 4" in that chat and Claude carries those out, asking first for anything that spends money,
  changes prices or creates shipments.
- **Phase A** runs on his Mac. **Phase B** moves the data collection onto the Tracker on EC2, with a
  "Morning brief" page, so it no longer depends on the Mac.

## Non-goals

- No automatic actions. The briefing never changes ads, prices, listings, shipments or orders by itself.
- No WhatsApp or email delivery for now (he chose Claude chat).
- No Flipkart in v1, because there is no Flipkart API access set up. Add it later via listing-file downloads or
  the Flipkart seller API.
- No reading of buyer messages, STEP or Voice of Customer in v1. They have no SP-API.

## Anti-goals

- A long report that takes as much time as the clicking it replaces.
- False alarms every day. A rule that keeps firing without leading to action gets its threshold raised or is dropped.
- Secrets in the briefing, chat or logs.

## Approaches considered

1. **A: Claude scheduled task plus a data script on the Mac.** Chosen first, because it can be useful within a day
   or two and doesn't touch the live app.
2. **B: collect on the EC2 Tracker and add a Morning brief page.** Chosen second, because it doesn't depend on the
   Mac, keeps history and is viewable on the phone. The Tracker already refreshes orders, FBA inventory, ads,
   portfolio and analytics daily, so much of the data is already there.
3. **C: browser automation of Seller Central, STEP, Flipkart and Shiprocket.** Not chosen: OTPs and page changes
   break it, and it would hold logins. Possible later as a weekly check of STEP and Voice of Customer only.

## Design

### Shared core: one collector, two homes (my call)

A new package `app/brief/` in the Tracker repo:

- `collect.py`: pulls each data source and returns one **snapshot** dict, one section per area. Each source is
  separate, so a failure in one is recorded as `"error"` in its section and the rest still run.
- `rules.py`: pure functions that take today's snapshot and recent history and return a list of **flags**:
  `{area, severity: action|off|fine, title, figure, compare, reason, suggested_action}`. These are unit-tested.
- `__main__.py`: the CLI `python -m app.brief --out <dir>`. It writes `snapshot-YYYY-MM-DD.json` and
  `flags-YYYY-MM-DD.json` into `<dir>` and keeps 35 days of history for comparisons.

Phase A runs this CLI on the Mac. Phase B runs the same code as a scheduler job on EC2. The source code is written
once; it reuses the Tracker's existing SP-API and Ads clients and fetchers where they exist (orders, FBA inventory,
ads reports).

### Data sources and rules for v1 (thresholds are my starting calls, to be tuned)

| Area | Source | Flag as action | Flag as off |
|---|---|---|---|
| Sales | SP-API Sales `getOrderMetrics` (yesterday by hour and day; same weekday over the last 4 weeks) | n/a | Yesterday's revenue more than 25% below the 4-week same-weekday average, or more than 40% above it (check for stock-out risk) |
| Top ASINs | Sales and Traffic report (daily, by child ASIN) | A top-20 ASIN with 0 units yesterday after selling on 5 or more of the previous 7 days | Sessions or conversion down more than 30% compared with the 7-day average |
| FBA stock | FBA Inventory API summaries plus 30-day units | Out of stock with sales in the last 30 days; under 14 days of cover (counting inbound stock) | 14–21 days of cover; excess stock with over 120 days of cover |
| Inbound shipments | Fulfillment Inbound API | Shipment in a problem state, or shipped more than 10 days ago and not yet receiving | Received count different from shipped count |
| Easy Ship / MFN | Orders API (unshipped MFN orders) | Orders past ship-by, or due today and not yet shipped; total unshipped count | Unshipped backlog more than 1.5 times the 7-day average |
| Ads | Ads API: yesterday's and 7 days' campaign reports | Campaign with over ₹500 spent and 0 sales in 7 days; account ROAS below 1.5 yesterday | Campaign spend up more than 50% compared with the 7-day average; budget-capped campaigns with ROAS above 4 (opportunity) |
| Returns | FBA returns report (last 7 days) | An ASIN with 3 or more returns in 7 days, or a return rate above 8% | Any new return reason of "defective" or "not as described" |
| Feedback | Seller feedback report | Any new 1–2 star seller feedback (removable within 60 days) | n/a |
| Account health | `GET_V2_SELLER_PERFORMANCE_REPORT` | ODR ≥ 0.8%, late shipment ≥ 3%, cancellation ≥ 2%, any new policy violation | Valid tracking rate under 97% |
| Listings | Suppressed / inactive listings report | Active ASIN suppressed or newly inactive | n/a |
| Shiprocket | Shiprocket API (orders) | Orders unassigned for more than 24 h; pickup pending for more than 48 h; NDR open | RTO count up compared with the 7-day average |
| Shopify | Shopify Admin API (orders, inventory) | A product with sales in the last 30 days now out of stock | Yesterday's revenue more than 30% below the 7-day average |

Product reviews: SP-API has no endpoint for individual reviews. v1 does not flag new 1–2 star reviews. The
weekly browser check (later) or Brand Analytics' Customer Feedback API (review topics) can cover this.

### Phase A: delivery

- A **Claude scheduled task**, "Morning brief", runs daily at 07:00 IST (cron `0 7 * * *`). It works in the
  Tracker worktree. It:
  1. runs the collector;
  2. reads the flags and snapshot;
  3. writes the briefing in the three sections, with numbered actions;
  4. saves a copy as `briefs/YYYY-MM-DD.md`.
- The task prompt fixes the format and limits: English; at most about 10 action items; amounts in ₹ with Indian
  grouping; each item gives the figure and its usual level; a source that failed is reported in one line rather
  than guessed.
- If the Mac is asleep or the Claude app is closed at 7:00, the task runs the next time the app opens. Phase B
  removes that dependency.
- Credentials are read from the existing local `.env` files (Tracker, amazon ads agent, Shopify, creator-tracker
  for Shiprocket). The collector never prints secrets.
- On the Mac, the Tracker needs its own uv virtualenv, because the repo's `venv/` is a Windows one.

### Phase B: EC2

- The collector runs as an APScheduler job at **06:30 IST** (UTC through `ist.utc_hhmm`, like the other jobs).
  It stores the snapshot and flags in a new `brief_snapshot` table (date, JSON), reusing data the other jobs
  already fetched where possible.
- A **Morning brief page** in the Tracker (admin only) shows the flags for any date in the same three sections.
  The route sits behind the existing login.
- A **read-only API route** for the Claude task returns that day's flags as JSON, authenticated with a dedicated
  token. The scheduled task then fetches it instead of running the collector locally.
- The Phase A local collector stays available as a fallback.

## Left to the builder

- Exact report types and request shapes per source; reuse of existing Tracker fetchers versus new calls.
- History storage format in Phase A (JSON files) and the migration in Phase B (Alembic).
- Tests: rules are pure and fully unit-tested; collectors are tested with recorded fixtures, without live calls.
- Wording of each flag's suggested action.

## Open questions for later

- Which actions he approves most often. Those are candidates for one-tap actions in Phase B.
- Whether to add a weekly STEP / Voice of Customer browser check.
