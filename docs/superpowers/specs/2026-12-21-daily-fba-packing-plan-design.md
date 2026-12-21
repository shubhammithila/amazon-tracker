# Daily FBA packing plan: design (21 Dec 2026)

Status: approved by Shubham in chat on 21 Dec 2026 ("Yes, write it"). This document now needs his review.

## 1. Why

- Today the Shipment tab plans **weekly**. Shubham uploads a sales CSV and a stock CSV. The app takes 7-day units × a multiplier (default 5), subtracts FBA stock, and he finalises the draft by hand.
- That is slow to react. On 21 Dec, 5 ASINs lost the Amazon Buy Box only because FBA ran out (Chuda 1 kg, Usna 5 kg, Jeera 2 kg, Makai Atta 2 kg, Moringa 2 kg). Shubham's goal: *never lose the Buy Box on Amazon*.
- The Projections tab already knows how much each product should hold at FBA (**Ideal FBA**). The packing plan should follow it **every day, by itself**.
- Chana Sattu shows as two products since its 15 Dec split. This gives a wrong buying number: one row reads 0 kg in FBA and "To purchase 1,147 kg".

## 2. Goals

1. One running plan whose To Ship quantities the app recomputes every evening from Projections and live FBA stock.
2. Markup set per product on Projections instead of one account-wide value.
3. A product's FBA target is split across its pack sizes by their 30-day sales.
4. The plan can't be edited during office hours, with an owner-only emergency unlock.
5. A split ASIN can be merged back into its product family, everywhere in the app.
6. Problems go to the morning brief. Nobody approves the plan before it goes live.

## 3. Non-goals

- Warehouse stock. The app still doesn't know what is on the warehouse shelf, and "To purchase" stays as today (Total − In FBA).
- Changing Amazon shipment creation, invoicing or the GST series.
- Measuring lead-time slips automatically.
- Flipkart, website or Easy Ship stock.

## 4. Anti-goals (would be a failure even if it "works")

- **A plan built on a failed or stale stock reading.** An empty reading would ask the warehouse to pack the whole target again.
- **Packed boxes counted twice**, or dropped from the plan.
- **The plan changing during packing hours** because someone edited Projections at noon.
- **Any repeat of the 19 Aug incident** in which a draft deletion destroyed 400 packed units. The nightly update must never delete, close or re-create plans or days.
- **A silent change.** Every nightly update must be explainable from what is on screen.

## 5. Decisions Shubham made (21 Dec 2026)

| # | Decision |
|---|---|
| D1 | Fill target = **Ideal FBA** (Projections), not Total stock to hold. The warehouse buffer stays in the warehouse. |
| D2 | **Markup is per product.** Growth stays account-wide ("growth is already there overall"). |
| D3 | Split a product's Ideal FBA across its pack sizes by the **last-30-day sales ratio**. |
| D4 | Subtract units in FBA (the Inventory API columns already used: fulfillable + inbound working/shipped/receiving + reserved + researching + future supply; damaged excluded) **and** packed units not yet invoiced. Invoicing happens only after the Amazon shipment is created, so an invoiced day is already in Amazon's inbound. |
| D5 | Update every evening at 8–9 pm. Projections edited during the day wait for that update. |
| D6 | Leave out ASINs with **fewer than 10 units in the last 30 days**, with a per-ASIN **force include** switch for new launches. |
| D7 | Leave out discontinued and inactive ASINs (MRP sheet Active = N). |
| D8 | **No manual plan changes from 9 am to 7 pm**, for everyone, owner included. An **emergency fail-safe** exists. |
| D9 | **One running plan**, updated in place. No new plan per day. |
| D10 | **Nobody finalises.** The update goes live by itself. Big errors are highlighted in the morning brief, and Shubham corrects them outside office hours. |
| D11 | **Remove the hold rule** (25 cartons / 500 units). |
| D12 | Sort by parent product as today. Category order: **Sattu, Chana, Flours, Staples, Misc, Seeds**, with **Howrah** last. Low-cover sizes are tagged urgent. |
| D13 | Fix the Chana Sattu duplicate **everywhere**: Profit, Projections, stock mapping and the plan. |

## 6. Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **A. One standing plan; the nightly job rewrites To Ship in place** | Reuses every packing, download and invoice path unchanged. No close/carry each day. | **Chosen** (D9) |
| B. A new plan every night, closing yesterday's and carrying its packed days | Runs the close/carry code daily. That code deleted 400 packed units once (19 Aug). A daily churn of plan ids also breaks history. | Rejected |
| C. A nightly draft that Shubham finalises | Goes against "live by itself" (D10). The warehouse waits on him. | Rejected |

## 7. Design

### 7.1 Product families: the merge link (D13)

- **Cause, measured on production 21 Dec.** `economics_daily` stores parent_asin = B0DK1LJ3N3 (itself) for the Chana Sattu 1 kg on every day 20 Nov–20 Dec. Amazon re-reported the history after the split. The Profit tab buckets by parent_asin, so the 1 kg became its own product.
  - `portfolio.repository.parent_of_children` still maps the 1 kg's FBA stock to B0DR322QYG, taken from older rows.
  - Result: the family row shows FBA 1,706 kg and 0 to purchase. The 1 kg row shows FBA 0 and to purchase 1,147 kg.
- **New table `family_merge`**: child_asin (unique) → family_parent_asin, note, created_at, created_by. Admin-only CRUD, with a small section on the Projections page.
- **Seed rows:** B0DK1LJ3N3 → B0DR322QYG and B0CWGY2LCP → B0DR322QYG.
- **Applied at read time in ONE function**, `portfolio.logic.family_of(child, parent)`. It returns the merge target if one exists, else the parent. Every grouping by parent must go through it:
  - the Profit `_dashboard` buckets;
  - Projections (built on `_dashboard`);
  - `_attach_stock` and the inventory child → row mapping;
  - the Shipment tab's category sales;
  - the new plan job.
- Stored data is never rewritten. Amazon's parent stays as reported.
- A test greps for parent_asin grouping outside `family_of`.
- **Detection:** when a child's reported parent differs from the parent stored on its earlier days, or a child becomes its own parent, the brief lists it under "Split / parent changed". It gives a one-click "merge into <old parent>" suggestion. Nothing merges by itself.

### 7.2 Per-product markup (D2)

- Projections gains an editable **Markup** column in the lead-times group: 1.0–5.0, one decimal, the existing bounds.
- On migration every product gets the account-wide value then in effect. The account-wide markup box is removed from Settings. A product with no saved markup uses the stored default.
- Formula unchanged except `markup` is per row: Ideal FBA = projection / 30 × lead total × markup.

### 7.3 The nightly plan update (D1, D3–D7, D9, D11)

**Jobs (APScheduler, IST):**
- **19:45:** `fba_inventory_refresh`, an evening run of the existing job.
- **20:30:** `fba_plan_update`. If the 19:45 run is not `done`, it retries the stock read once at 20:30. If that fails too, it stops (see below).

**Per active product row (Projections, after the merges):**
1. `target_kg` = that row's Ideal FBA, using Projections as saved at 20:30. Daytime edits therefore reach the plan only at night (D5).
2. **Eligible sizes:** child ASINs of the row that are:
   - Active in the MRP sheet (D7);
   - ≥ 10 net units in the last 30 days, summed over FBA + Easy Ship + Flex SKUs of the ASIN, or force-included (D6);
   - known weight;
   - an FBA SKU.
   A size with no FBA SKU is not dropped silently: it is listed in the brief.
3. **Share** of size *i* = its 30-day kg ÷ the sum of the eligible sizes' 30-day kg (D3). A force-included size with no sales gets a floor share of 10 units' worth (builder may tune; named constant).
4. `target_units_i` = target_kg × share_i ÷ weight_i.
5. `have_i` = FBA held units (D4, the 19:45/20:30 reading) + packed units on days with **no invoice_id** (open, submitted, verified or held).
6. `to_ship_i` = round_to_10(max(0, target_units_i − have_i)), using the existing `round_to_10` with its "a real need never rounds to 0" rule.

**Writing:**
- The job updates `shipment_plan` (To Ship) on the active plan's items. It inserts rows for newly eligible sizes. Rows that are no longer eligible are set to **To Ship = 0** with a reason, never excluded or deleted, so packed boxes always keep a plan row (the GST-line rule).
- It never creates, closes or finalises plans. It never touches days or packing entries.
- If no active plan exists, it creates one, once, as active, and says so in the brief.
- Stored per row: target_units, have_units, share, reason (`ok`, `below_10_units`, `inactive`, `no_fba_sku`, `force_included`, `no_projection`). Each run is recorded (`plan_update_run`: started, finished, status, stock run id, rows changed, total before and after) so the screen and the brief can explain every number.
- **Hold rule removed (D11):** `is_held` and its thresholds are deleted from submit. Days go open → submitted → verified → shipped. Existing held days are released to `submitted` by a migration.
- **Over-pack:** if a target drops below what is already packed, the existing `over_packed` warning shows. Nothing is blocked.

**Refusals (anti-goal 1). The job writes NOTHING and the brief says why if:**
- there is no `done` stock reading less than 2 h old;
- the reading was `refused` (dozens of SKUs at zero, the existing guard);
- Projections fails to build;
- the new plan total differs from yesterday's by more than ±50% (a named setting).
  - Yesterday's quantities stay live. Shubham can apply the update by hand with the emergency unlock (7.5).

### 7.4 Sorting and urgency (D12)

- Category order changes to: 1 Sattu, 2 Chana, 3 Flours, **4 Staples** (today's "Rice" bucket renamed), **5 Misc** (today's "Rest"), **6 Seeds**. Brand rank keeps Mithila before Howrah, so Howrah comes last.
- `CATEGORY_LABELS`, the ORDER BY in `load_plan_items`, and the Projections/Profit category order all change together. Tests pin the order.
- **Urgent tag:** a size whose FBA cover is below its product's lead total gets "Urgent". Cover = have_i ÷ (30-day units ÷ 30), in days. Urgent sizes sort first **within their product**. Category and product order stay as they are. The packing screen and the printed sheet show the tag.

### 7.5 Office-hours lock and emergency fail-safe (D8)

- **Locked window: 09:00–19:00 IST, every day.** Enforced in the server, not just the page.
- **What the lock blocks:**
  - every plan-row write: To Ship edits, exclude/restore, SKU edits, add row, force include, and generate/upload;
  - Projections edits that feed the plan: markup, seasonal, lead times and settings. These would otherwise only take effect at night anyway. Blocking them keeps the screen from showing a target the plan doesn't follow.
  - Blocked writes return HTTP 423 with "Locked 9 am–7 pm. Use Emergency unlock if needed".
- **What the lock doesn't block:** packing entries, submit/verify/reopen of days, shipment creation, invoices, downloads. These are the warehouse's daytime work.
- **Emergency unlock:** owner role only, a button with a required reason.
  - It opens a 30-minute window, shown as a countdown banner on every page.
  - It is logged (`plan_lock_override`: who, when, reason, ended) and listed in the next morning brief.
  - While open, Shubham can also press **"Run plan update now"**, which runs 7.3 immediately with the same refusals, plus a "force" tick that skips only the ±50% check.
- Outside the window everyone with plan rights can edit as today. The 20:30 job overwrites To Ship. A manual evening edit therefore lasts until 20:30, or until the next night if made after 20:30. The screen shows "Last updated by the 20:30 run / by <user> at <time>".

### 7.6 Morning brief section "FBA packing plan"

Always present, with these lines:
- Last night's run: status, rows changed, total units/kg vs the night before, the stock reading used.
- **Errors (top of Needs action):**
  - a refused run and why;
  - a product with no projection;
  - an eligible size with no FBA SKU;
  - a total change above ±50%;
  - a split or parent change (7.1);
  - any emergency unlock used.
- Urgent sizes (cover below lead time), biggest gap first.
- Sizes left out because of < 10 units, so a new launch can be force-included.

The brief script reads these from a new read-only endpoint, `GET /shipment/plan-update/latest`.

## 8. Constraints

- Timezone: all schedules and the lock are IST. The server runs UTC, so convert with the existing `*_utc` helpers in `scheduler.py`.
- SQLite in WAL mode on EC2. New tables use Alembic migrations, as the existing ones do.
- `update-ec2.sh` backs up before every deploy. Keep it.
- Tests must not reach Amazon (`conftest.no_live_inventory`).
- Inventory API pacing (0.6 s per page, 2/5/15 s retries) is already in `app/inventory`. The evening run reuses it.

## 9. Left to the builder

- Table and column names, beyond those named above.
- The exact page layout for the merge list, the markup column and the lock banner. Keep it within the current Projections/Shipment style (use the emil design skills for the banner and button states).
- The floor share for force-included sizes with no sales (named constant).
- Whether the weekly CSV upload stays as a manual fallback. Suggested: keep it, but behind the lock and with a warning that the 20:30 run will overwrite it.

## 10. Builder check (read as the builder; no subagent available)

Questions a builder would have, and where they were settled:
- *Which 30-day window?* The same as Projections: the last 30 days ending yesterday, net units. (Settled here; the Profit tab's window.)
- *Multi-flavour parents?* Projections already has one row per flavour. Each flavour row's sizes are split within that flavour. (Existing behaviour.)
- *A packed day whose invoice is recorded the next morning?* It counts as packed (subtracted) until the invoice exists. After that it is already in Amazon's inbound per D4. No gap.
- *What if Amazon's inbound reading lags the shipment creation by hours?* Shipment creation → invoice → Amazon inbound usually happens within the same day. If an invoiced day is not yet in inbound at 20:30, it would be planned again. **Builder's call:** also subtract invoiced days from the last 48 h whose Amazon shipment id is not yet in the inventory reading's inbound. Mark this as a check in tests.

**Refinement made while planning (21 Dec):** the 48 h rule above is replaced by an exact one. Each day gets `shipment_confirmed_at`, stamped when the Amazon shipment is confirmed. An invoiced day counts as "have" only if it was confirmed after the stock reading started. Days confirmed before the reading are already in Amazon's inbound figures.
