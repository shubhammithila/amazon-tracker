# Portfolio and the dynamic FBA planner in the Shipments tool: build spec (26 Dec 2026)

**For:** the AI coding agent (or developer) working in the Shipments tool's own code
(shipments.mithilafoods.com, "Mithila Tools – Ops & Dispatch").
**From:** the Amazon Tracker EC2 app (13.233.144.148), which runs all of this today. Commit 2e9b6ef.
**Owner decisions (26 Dec 2026):**
- The Shipments tool computes everything itself. It does not read the numbers from EC2.
- Both apps run side by side, with a daily match check, before EC2 is switched off.
- Build order: data first, then Projections + the planner, then Profit, then the other tabs.

This is a logic spec, not a design spec. Use the Shipments tool's existing look and components.
Where a rule says "measured", the number came from the live account, and the rule exists because a
simpler rule gave a wrong answer on real data. Don't simplify those rules away.

---

## 0. How to use this document

1. Read sections 1–3 first (why, the ground rules, what already exists). They apply to every phase.
2. Build one phase at a time (sections 4–7). Each phase ends with a **match check** (section 8). A
   phase is done only when its check passes. Tests passing is not enough.
3. Every number in a worked example is a test case. Put them in your test suite as they are.
4. Section 10 holds the owner's answers to the open points.

---

## 1. Why, goals, non-goals, anti-goals

**Why.** The ops team works in the Shipments tool every day: Shipment Maker, Daily Packing and GST
Invoices. Today Shipment Maker builds a plan from CSVs someone uploads. On EC2 the plan follows
Amazon stock and demand every night by itself (the "dynamic planner"), and the Portfolio pages (Profit,
Projections, Repeat customers, Customer value, Analytics) tell the owner what to scale, kill and buy.
Two apps means two logins, two SKU maps and two places for a number to be wrong. The goal is one app.

**Goals.**
1. Shipment Maker's plan updates itself every night from Projections and live FBA stock. Nobody
   uploads or approves it.
2. Portfolio's five pages work in the Shipments tool with the same numbers as EC2.
3. One SKU map (Catalog → Channel SKUs) and one item master (weights, categories, Active flag) feed
   everything.

**Non-goals.**
- Warehouse shelf stock in "To purchase". It stays Total to hold − FBA stock, as today on EC2.
- Changing how Amazon shipments, box labels, invoices or the GST series work.
- The EC2 Ads tab (bid rules, negatives, keyword growth) and the price tools. They are not part of
  Portfolio. They stay on EC2 for now.
- Flipkart or website stock planning.

**Anti-goals** (these count as failure even if everything else works).
- **A plan built on a failed or stale stock reading.** An empty reading would ask the warehouse to pack the
  whole target again.
- **Packed boxes counted twice, or dropped.** The planner must never delete or re-create a plan, a
  packing day or a packing entry. On 19 Aug a draft deletion on EC2 destroyed 400 packed units.
- **The plan changing during packing hours** (09:00–19:00 IST).
- **A silent change.** Every nightly change must be explainable from what is on screen.
- **A margin that looks precise but isn't.** Every margin is before COGS (product cost). The page
  must say so.
- **Customer PII stored.** Repeat-customer keys are salted hashes. A raw email is never kept.

---

## 2. Ground rules (every phase)

| Rule | Detail |
|---|---|
| **Time** | All schedules, windows and the lock are IST (UTC+5:30). Store timestamps in UTC. |
| **Windows end yesterday** | "Last 30 days" = the 30 days ending yesterday (IST). Today is partial: ad charges land hours after the sale. |
| **Money is ex-GST** | Amazon fees: subtract each fee's `taxAmount` (18% GST on fees, ITC is claimed). Flipkart and website sales: gross ÷ 1.05 (5% GST on every food SKU; use the HSN master's rate if present, default 5%). |
| **Ratios are recomputed, never averaged** | A parent's or a category's Net %, TACOS, ACOS, return % = sum of numerators ÷ sum of denominators. Never the mean of children's percentages. |
| **Unknown is not zero** | No denominator → `null`, shown as "—". A product with no sales has no TACOS. It does not have a TACOS of 0%. An unknown pack weight → "—" kg, never 0 kg. Flipkart ad spend is unknown (no API): `null`, not 0. |
| **One grouping function** | `family_of(child, amazon_parent, merges)` = the owner's merge if one exists, else Amazon's parent, else the child itself. Every "group by product" in every page and job goes through it. Add a test that fails if code groups by parent ASIN directly. |
| **Flavour split** | An Amazon parent whose children carry 2+ different item names (e.g. 5 roasted chana flavours) becomes one row per flavour. Flavour id = the lowest child ASIN of that name, taken from every child ever stored, so it doesn't change with the date range. |
| **FBA SKU test** | A merchant SKU is FBA when its **last token** is `FBA`, splitting on space, underscore and hyphen (`0.5kg cs 1 FBA`, `HF_CBchana_0.25kg_FBA`). Token test, never substring: `fbagel 1kg` is not FBA. On EC2, splitting only on spaces once misfiled 27 SKUs and hid 798 FBA units. |
| **Weight** | Pack weight comes from the item master (kg). `line_weight(units, weight)` = units × weight, rounded to 3 decimals. |
| **Inactive** | Item master Active = N → hidden by default, but its sales are **named** in a banner ("11 inactive SKUs still sold ₹67,193"), never silently dropped. A toggle shows them. Totals must satisfy all = active + inactive to the paisa. |
| **Category order** | 1 Sattu, 2 Chana, 3 Flours, 4 Staples, 5 Misc, 6 Seeds; Mithila before Howrah, so Howrah comes last. The default category comes from keyword rules (first match wins): sattu→1; atta/besan/flour/maida/suji/sooji/powder→3; chana/chickpea/chholay/cholay→2; rice/chawal/moori/chuda/chura/poha/murmura/lai→4; seed/"til "/tilkut/revdi/flax/posta/sesame→6; otherwise 5. The owner can override any product. The Shipments tool's Catalog → Categories ("House of Sattu" etc.) should be the stored choice. Map it to these six. |

---

## 3. What the Shipments tool already has (seen 26 Dec 2026)

| Already there | Use it for |
|---|---|
| Catalog → Items (`/api/item-master/items`): name, brand, pack size, Active, HSN, GST | The item master: weight, Active, brand, GST rate |
| Catalog → Channel SKUs (`/api/item-master/channel-skus`): ASIN, FNSKU, Amazon FBA SKU, Sellerflex FNSKU/SKU, Easy Ship SKU, FSN, Flipkart SKU, Shopify SKU, Blinkit | The one SKU → ASIN map for every channel. EC2's sync downloads this export today. |
| Catalog → Categories | Category per product (map to the six above) |
| Admin → Connectors: SP-API, Flipkart | Amazon Data Kiosk, Reports, FBA Inventory; Flipkart orders and returns |
| FBA Inbound → Shipment Maker (`/fba/plan`, `/api/fba/shipment/active`, `/plans`, `/draft`, `/fcs`) | The plan screen. Same columns as EC2's: Sales, Proj, FBA Stock, Deficit, To Ship, In Stock, day columns, Packed, Shippable, To Pack, To Make. |
| Daily Packing (`/api/fba/packing/{date}`), GST Invoices (`/api/fba/invoice/next-number`), Product Rates | Packing days, invoice ids: what the planner reads as "have" |
| Website Shipments, Flipkart Shipping modules | Order data. Check whether these tables already hold every order with SKU, status and value. If they do, Phase 1 reuses them rather than pulling twice. |
| Users & Access with roles (Super Admin, Ceo, Operations-head, Warehouse Operations, E-Com Team, Ops-staff, CRM) | Who may unlock the plan and edit Projections |

**Missing (Phase 1 adds these):**
- Shopify connector (website orders).
- Shiprocket connector (freight, RTO, COD charges).
- Meta Ads connector (website ad spend).
- Amazon Ads API connector (SP/SB/SD spend and attributed sales, for ACOS and SB attribution).
- Daily stores for each, and the scheduled jobs.

**Shipment Maker today vs the dynamic planner:**

| Shipment Maker today | Change |
|---|---|
| "Generate New Plan (Upload Sales & FBA Stock CSVs)" | Nightly job replaces it. Keep the upload as a fallback, but behind the lock, with a warning that the 20:30 run will overwrite it. |
| Min cartons / min units to ship (hold rule, 25 / 500) | **Remove.** Owner decision D11 (21 Dec): days go open → submitted → verified → shipped. Release held days once, at migration. |
| Sales (7D) column | Becomes **Sales (30d)** = Amazon units in the last 30 days (tooltip says so) |
| Proj | Target units (below) |
| FBA Stock | Units held at FBA from the stock reading |
| Deficit | Target − have |

---

## 4. Phase 1: data layer

All jobs are idempotent: a re-run replaces the days it carries. Each job writes a run row (started,
finished, status, rows, error) so the screens can say how fresh their data is.

### 4.1 Amazon economics, per day per child ASIN (feeds Profit, Projections, the planner)

- **Source:** SP-API Data Kiosk, GraphQL schema `analytics_economics_2024_03_15`. It isn't in the
  normal SP-API model list; it's under `schemas/data-kiosk`. Query per child ASIN and per day.
  Also query at MSKU grain, which is used for the merchant/FBA split only (presentation, never totals).
- **Fields:** `childAsin`, `parentAsin`, `sales.orderedProductSales`, `sales.refundedProductSales`
  (or ordered − `netProductSales`), `netUnitsSold`, `unitsOrdered`, `unitsRefunded`, `fees[]`
  (`feeTypeName`, `charges[].aggregatedDetail.totalAmount`, `taxAmount`), `ads[]` (`adTypeName`,
  `charge.totalAmount`: careful, `charge` IS the aggregatedDetail), `netProceeds.total`.
- **Gotchas:**
  - A bad field selection returns "We encountered an internal error", not a syntax error.
  - A query takes 1–2 minutes. Run it in the background, never inside a web request.
- **Store:** one row per (day, child ASIN, grain), with fees stored ex-GST. Keep 90 days for Profit and
  Projections. Analytics keeps monthly rows from Nov 2024 (section 7.3).
- **Nightly at 07:30 IST:**
  - Fetch the days not held yet (at most 7 per run, so a gap catches up over a few nights).
  - Also **re-fetch the last 30 days of economics**, because Amazon posts fees late. Measured: one day
    held ₹92 of fees when first fetched and ₹29,379 a day later.
- **Fee-drop guard:** for a day older than 10 days, if a re-fetch has fees **below 85%** of what's
  stored, keep the stored day and log it. On 4 Oct, Amazon returned a month with FBA and closing fees
  missing (≈ ₹19,000/day).
- **Per size row:**
  - sales = orderedProductSales.
  - refunded = refundedProductSales, or ordered − netProductSales, or 0.
  - units = netUnitsSold; units_ordered = unitsOrdered; units_refunded = unitsRefunded.
  - fees = each fee ex-GST; fee_gst = sum of the taxAmounts.
  - ad_spend = sum of `ads[].charge.totalAmount`.
  - **net = netProceeds.total + fee_gst** (Amazon's net is after fees incl. GST and after ads; adding
    the GST back makes fees ex-GST).
  - net_pct = net / sales; tacos = ad_spend / sales; fees_pct = fees / sales; refunds_pct =
    refunded / sales; returns_pct = units_refunded / units_ordered.
  - weight_ordered_kg = units_ordered × weight.
  - net_per_kg = net / (units × weight).

### 4.2 Amazon Ads (Profit only: ACOS, SB attribution; Customer value: CAC)

- Amazon Advertising API reports, per day: SP per advertised ASIN (cost, attributed sales,
  clicks, impressions, purchases); SB per ad group; SD per ASIN. Keep 60 days, nightly at 08:00 IST
  with a 14:00 retry. One report covers at most 31 days.
- **ACOS = ads cost / attributed sales**, only when cost > 0. Cost with zero attributed sales = "∞"
  (flag `acos_infinite`). **No verdict may branch on ACOS** (owner: "TACOS play a role, ACOS doesnt").
  It is a column only. Write a test that changes the ads figures and asserts no verdict changes.
- **SB spend to ASINs, per day:**
  1. An ad group with one ASIN: all its spend goes to that ASIN, if the ASIN has an economics row that day.
     Otherwise it's unattributable.
  2. An ad group with several ASINs: split by each ASIN's **sales share that day**. If none of its ASINs
     sold that day, all of it is unattributable. Equal split is wrong. Measured: ad group
     406048686897409 spent ₹18,342 over 3 ASINs, one with no sales, and an equal split billed that ASIN ₹6,114.
  3. Rounding: every share except the last is rounded to the paisa. The last share = the amount − the running sum.
  4. **Unattributable** (Brand Store ads etc., ≈ ₹11,114/month) is spread over every (day, ASIN) by
     its share of total sales, so Portfolio's ad total reconciles exactly with the Ads total.
  5. Conservation test: allocated + spread = SB spend, to the paisa.

### 4.3 FBA stock reading (Projections, the planner)

- SP-API FBA Inventory summaries (`/fba/inventory/v1/summaries`, details=true). Pace 0.6 s per page;
  retry after 2, 5 and 15 s.
- **Runs at 07:45 IST and 19:45 IST** (the evening run is the planner's).
- FBA SKUs only (token rule, section 2). A Flex SKU's 999 fulfillable is a placeholder, so never count it.
- **held = fulfillable + inbound_working + inbound_shipped + inbound_receiving + reserved (total,
  incl. FC transfer) + researching + future supply (reserved + buyable).** Unfulfillable (damaged) is
  excluded. Owner's rule, 13 Oct: stock counts as at FBA from shipment creation onward.
- Held per ASIN = the sum over all its FBA SKUs (an ASIN can carry two).
- **Empty-read guard:** ≥ 10 SKUs and every one at 0 held → the run is `refused` (a failed read, not an empty
  warehouse). The previous good reading stays the one in use.

### 4.4 Flipkart sales, per day per ASIN

- From the Flipkart Seller API (connector exists): order items for 45 days, returns for 30 days.
- Map SKU/FSN → ASIN via Channel SKUs. Unmapped SKUs are skipped and **listed with their ₹** in the
  run's notes.
- Per item (skip CANCELLED; count each orderItemId once):
  - day = orderDate in IST.
  - sales += sellingPrice ÷ 1.05.
  - **fees += sellingPrice × (1 − settlement rate)**. The rate is per SKU: settlement ÷ listing price,
    from the Flipkart price job's settlement calculator. Only rates between 0.3 and 1 are kept; the
    median rate (else 0.70) is the fallback. The screen labels these fees "estimated".
  - Returned (status RETURNED or RETURN_REQUESTED, or a live return in the returns list that isn't
    cancelled or rejected): units_refunded += qty; refunded += sellingPrice ÷ 1.05.
- ad_spend = `null` (no Flipkart Ads API).
- net = sales − refunded − fees.

### 4.5 Website sales, per day per ASIN (needs the Shopify + Shiprocket connectors)

- **Orders kept:** not influencer-tagged, not cancelled, and not still unshipped more than 3 days after the order.
- **Fees per order:**
  - forward freight = per Shiprocket charge, max(applied-weight amount or freight charges, charged amount);
  - RTO freight = the real RTO charge, else equal to forward freight (flagged estimated);
  - COD fee (Shiprocket `cod_charges`);
  - gateway fee = order total × rate (payu 2%, phonepe 1.5%, razorpay 2%; placeholders until real gateway
    data arrives);
  - Amazon-MCF orders (MCF was turned off 11 Dec) use the median Shiprocket freight, flagged.
- **Spread an order to its lines by line value.** Per line:
  - sales += order total × share ÷ 1.05; fees += fees × share.
  - Status RTO: units_refunded += qty and refunded += the line's sales.
  - Otherwise a Shopify refund adds refunded += refund × share ÷ 1.05.
- **Meta ad spend → website rows** (owner 25 Dec):
  1. Each Meta ad-day (both ad accounts) names a product family by keywords in its campaign, ad set or
     ad name. The family list is in `channel_sync.py` `FAMILIES`: pea, abc, beetroot, moringa, …,
     makhana, thekua.
  2. Spend that names a family goes to that family's ASINs by **their website sales that day**. If none
     sold that day, it goes by their sales over the window.
  3. Spend with no family is spread over **every** website ASIN by that day's sales, else by the window's sales.
  4. A family with spend but no sale that day gets a zero-sales row carrying the spend.
  5. Google Ads spend: same rule, once a Google Ads connector exists (paused today).
- **Website net = sales − refunded − fees − ad_spend** (like Amazon's net, which is after ads).

### 4.6 The channel store

`channel_sales_daily(day, channel ∈ {flipkart, website}, asin, units_ordered, units_refunded, sales,
refunded, fees, ad_spend nullable, net, synced_at)`, key (day, channel, asin).
- A run replaces every (channel, day) it carries; duplicate keys within a run are added up.
- Runs at 06:30 IST over the last 35 days.
- Validate each row: channel known, day ISO, ASIN 10 characters, numbers numeric. Refuse the whole
  import otherwise.
- Expose coverage per channel (first day, last day, last sync) for the Profit page's note.

### 4.7 Other inputs

- **Ratings:** the parent's star rating and review count (EC2 scrapes them; Amazon pools reviews over a
  variation family, so it's a parent fact, never per size). Use the newest scraped size of the family.
  Port EC2's scraper for this (section 10, answer 2).
- **Family merges table** `family_merge(child_asin unique, family_parent_asin, note, created_by, created_at)`.
  Seed: B0DK1LJ3N3 → B0DR322QYG and B0CWGY2LCP → B0DR322QYG (the Chana Sattu split of 15 Dec). Admin-only
  CRUD. Stored Amazon data is never rewritten.
- **Split detection:** if a child's reported parent differs from its parent on earlier days, or it
  becomes its own parent, list it (brief + a "merge into <old parent>" suggestion). Nothing merges by itself.

### 4.8 Job schedule (IST)

| Time | Job |
|---|---|
| 06:30 | Flipkart + website + Meta → channel store |
| 07:30 | Amazon economics (missing days + re-fetch 30) |
| 07:45 | FBA stock reading |
| 08:00, retry 14:00 | Amazon Ads reports |
| 09:00 | Analytics months |
| 10:00 | Repeat-customer report |
| 19:45 | FBA stock reading (evening) |
| 20:30 | Plan update (section 5.2) |

---

## 5. Phase 2: Projections and the dynamic planner

### 5.1 Projections (how much to hold and to buy)

**One row per product (after merges and the flavour split), same products as Profit.**

**Inputs per row:**
- kg_30d / kg_7d = weight **ordered**, all channels (Amazon + Flipkart + website), last 30 / 7 days ending yesterday.
- amazon_kg_30d / 7d = Amazon units ordered × weight. A size with no channel split counts as all-Amazon.
- Editable per product: seasonal (0–10, default 1.0); lead times in whole days: supplier→WH (default 5),
  packing (2), WH→IXD (10), IXD→FBA (5), each 0–365; safety days (default 7, range 0–60).
- Account-wide settings: growth (−0.9 to 5.0; **live 1.0 = +100%**); slips % per leg, 0–300 (**live
  40 / 30 / 40 / 30**; code defaults are 40/30/50/30 and growth 0.3, so copy the live values at cutover).
- Per-product values come from, in order: saved by row key → saved under the same normalised name
  (case/space/hyphen-insensitive only) → a hand-kept defaults file by name → the global defaults.
  Show which one was used.

**Formulas:**

| Figure | Formula |
|---|---|
| Daily rate | **max(kg_7d / 7, kg_30d / 30)**; no 7-day figure → kg_30d / 30; no kg_30d → null |
| Amazon daily rate | the same on Amazon kg |
| Uplift | seasonal × (1 + growth) |
| Projection 30d | daily × uplift × 30 |
| Lead total | supplier→WH + packing + WH→IXD + IXD→FBA |
| WH buffer (days) | Σ leg × slip% of that leg |
| Safety kg | Amazon daily × uplift × safety days |
| **Ideal FBA** | Amazon daily × uplift × lead total + safety kg (**Amazon only**) |
| **Total stock to hold** | daily × uplift × (lead total + WH buffer) + safety kg (**all channels**) |
| Ideal WH | total − ideal FBA |
| Cover days | lead total + WH buffer + safety days |
| In FBA / transit (kg) | latest good stock reading: held units × item-master weight, mapped child → row by flavour id, else parent, else itself. Weigh from the item master, not the 30-day sizes, so a size that didn't sell this month still counts. |
| To purchase | max(0, total − FBA kg). Warehouse stock is not subtracted (non-goal). |

- The ×1.5 markup and the 7-day weighting setting were **removed on 25 Dec**. Don't port them.
- Show a stale banner when the stock reading is older than 36 h.
- Name stock held for a product with no row, from 5 kg up.
- Projections is **never locked** (owner, 28 Dec): edit it any time. Edits reach the plan at the 20:30 update.

**Worked example (a test case):**
- Inputs: 3,000 kg in 30 days and 840 kg in 7 days overall; Amazon 1,800 kg and 490 kg; seasonal 1.0;
  growth 1.0; leads 5/2/10/5; slips 40/30/40/30; safety 7; 1,500 kg at FBA.
- Results:
  - daily = max(120, 100) = **120**; Amazon daily = max(70, 60) = **70**; uplift 2; projection **7,200 kg**;
  - lead 22; buffer 2 + 0.6 + 4 + 1.5 = **8.1**; safety 70 × 2 × 7 = **980**;
  - **Ideal FBA** 70 × 2 × 22 + 980 = **4,060**;
  - **Total** 120 × 2 × 30.1 + 980 = **8,204**;
  - Ideal WH **4,144**; **To purchase 6,704**.
- Lever checks (total / FBA / WH):

  | Change | Total | FBA | WH |
  |---|---|---|---|
  | growth 50% | 6,153 | 3,045 | 3,108 |
  | seasonal 1.5 | 12,306 | 6,090 | 6,216 |
  | safety 14 | 9,184 | 5,040 | 4,144 |
  | safety 0 | 7,224 | 3,080 | 4,144 |
  | WH→IXD 7 days | 7,196 | 3,640 | 3,556 |
  | WH→IXD slip 50% | 8,444 | 4,060 | 4,384 |
  | quiet week (560 kg overall / 280 kg Amazon in 7 days) | 6,860 | 3,480 | 3,380 |

### 5.2 The nightly plan update (20:30 IST)

**One running plan, updated in place.** No new plan per day, and nobody finalises it.

**Per Projections row (inactive rows included, so their sizes get a reason):**
1. target_kg = the row's **Ideal FBA**, as saved at 20:30.
2. Each size gets one reason, checked in this order:
   1. `inactive`: Active = N;
   2. `no_weight`;
   3. `no_fba_sku`;
   4. `force_included`: the owner's switch, for new launches;
   5. `below_10_units`: fewer than **10 Amazon net units** in 30 days;
   6. otherwise `ok`.
   - The FBA SKU for an ASIN is chosen in this order: the stock reading's SKU holding the most units, then the
     item master's Amazon FBA SKU, then the SKU already on the plan row.
3. Basis kg for each eligible size (`ok` or `force_included`) = **Amazon 30-day net units** × weight. A forced size counts
   at least 10 units' worth.
   - Share = basis ÷ the sum of the eligible sizes' basis.
   - **Amazon units only (owner, 26 Dec).** The 10-unit rule and the Sales (30d) column use them too.
4. target_units = round(target_kg × share ÷ weight).
5. **have** = FBA held units (latest good reading) + packed units on days the reading can't contain yet:
   - a day with `shipment_confirmed_at` **after** the stock read started; or
   - a day with no confirmation time and **no invoice**.
   - An invoiced day without a confirmation time is older than the field and is already in Amazon's inbound.
   - The Shipments tool must stamp `shipment_confirmed_at` when the Amazon shipment is confirmed.
6. to_ship = round_to_10(max(0, target − have)), and 0 when target ≤ have.
   - round_to_10 rounds halves up (25 → 30, not 20).
   - **A real need never rounds to 0:** 4 → 10. A stockout costs the Buy Box, which costs more than 6
     extra units.
7. Urgent = cover < lead total, where cover = have ÷ (Amazon 30-day units ÷ 30), in days. Sort urgent
   sizes first within their product. Category and product order stay as they are.
8. A size not eligible stays in the result with To Ship 0 and its reason.

**Refusals: write nothing, record why, and leave yesterday's quantities live, when:**
- there is no `done` stock reading less than **2 h** old (try one fresh read first, if the last
  good one is older); or
- the newest reading was `refused`;
- Projections fails or has no rows (its 30 days aren't all stored yet: after a fresh install, or
  before the 07:30 job);
- the new plan total differs from the **last applied (not dry) run** by more than **±50%**, unless forced.

**Writing (one transaction):**
- Update each existing plan row:
  - To Ship;
  - target, have, share, reason, urgent, cover;
  - Sales (30d) = Amazon 30-day units; Proj = target; FBA Stock = held units; Deficit = target − have;
  - updated_at; updated_by = "nightly" or "manual".
- A row no longer in Projections → To Ship 0, reason `no_projection`.
- Insert rows for newly eligible sizes (ok / force_included only).
- **Never delete, close, finalise or re-create a plan, a day or an entry.** If no active plan exists, create
  one ("Daily plan YYYY-MM-DD"), once, and say so.
- Over-pack (target below what's already packed): show the existing over-packed warning. Block nothing.
- Record every run (`plan_update_run`):
  - started, finished;
  - status ok / refused / failed;
  - reason, stock reading id, rows changed;
  - total before / after;
  - dry, forced, source.
- Only one run at a time: a second one is refused.

**Dry mode:** a setting `PLAN_UPDATE_LIVE`, default **false**. While false, the run computes and records
everything but writes no plan rows. This is the mode for the side-by-side period (section 8).

**Run now:** a button (allowed only when unlocked) runs the same code at once. It can tick "force" (skips only the
±50% check) and "dry".

### 5.3 Office-hours lock, unlock and Lock now

- **Locked 09:00–19:00 IST, every day, enforced on the server** (HTTP 423, "Locked 9 am–7 pm. Use
  Emergency unlock if needed."). 09:00:00 is locked; 19:00:00 is not.
- **Blocked while locked:** every plan-row write (To Ship edits, exclude/restore, SKU edits, add row,
  force include, CSV upload, Run now). **Projections edits are not locked** (owner, 28 Dec): they reach
  the plan at the next 20:30 update.
- **Not blocked:**
  - packing entries;
  - submit / verify / reopen of days;
  - shipment creation, invoices and downloads (the warehouse's daytime work).
- **Emergency unlock:**
  - who: ops or admin roles (see section 10 for the Shipments tool mapping);
  - it needs a **reason and a separate unlock password** (an app secret, `PLAN_UNLOCK_PASSWORD`, not
    a login); compare it in constant time;
  - it opens **30 minutes**;
  - it is logged (`plan_lock_override`: who, reason, started, ends, ended) and named in the next morning brief;
  - a wrong password gets 403 and is logged;
  - with no password configured it answers 503; a missing reason gets 400;
  - only one override can be open at a time (409).
- **Lock now:** ends an open unlock at once. Outside the window it also locks the plan until 09:00 IST,
  when the window takes over, unless the password lifts it. Store it as one settings row
  `{until (UTC), by}`. The message reads: "Plan locked by {by} until 9 am. Unlock with the password if needed."
- **The banner has four states:**
  1. window locked → Unlock;
  2. unlock open → red banner with a countdown and Lock now;
  3. manual lock → Unlock;
  4. evening open → a quiet line and Lock now.
- The unlock form sits inline (reason + password), not in a browser prompt. After any change, the page
  reloads the plan.
- **No plan (after a delete):** the page shows a "Run plan update" button and refreshes the run history.
  The Sales header reads "Sales (30d)" on daily plans.

### 5.4 Morning brief feed

`GET /…/plan-update/latest` → the newest run (status, reason, rows changed, totals, stock reading
used, dry, forced) + the force-included ASINs.

The brief shows:
- **Errors:**
  - a refused run and why;
  - a product with no projection;
  - an eligible size with no FBA SKU;
  - a change above ±50%;
  - a split or parent change;
  - any unlock used.
- Urgent sizes, biggest gap first.
- Sizes left out for being under 10 units, so a launch can be force-included.

---

## 6. Phase 3: Profit (the main Portfolio page)

**Grain:** a pack size (child ASIN) → parent product (family_of, flavour split) → category → totals.
A parent's money is **the sum of its sizes**, never a separate parent query.

**Channel merge:**
- Each size keeps its Amazon figures in `by_channel.amazon`. Flipkart and website rows for its ASIN (summed
  over the window) are added to the top-level sales, refunded, fees, net, units and weight. Every ratio is
  recomputed from the sums.
- An ASIN that sold only off Amazon still gets a row (empty Amazon part).
- Fees gain lines "Flipkart fees (estimated)" and "Website shipping and payment".
- **ad_spend** = Amazon + website (Meta) spend. Flipkart's is unknown, so it's left out, not added as 0.
- **TACOS = ad_spend ÷ all-channel sales.**
- **Verdicts use all-channel figures** (owner, 24 Dec).

**Screen controls:**
- window: 7/30/90 days or a date picker (any range inside stored days; refuse a range touching a gap);
- channel switch All (default) / Amazon / Flipkart / Website, which swaps the figures for `by_channel[ch]`;
- "Show split" sub-rows; a channel mix bar; a coverage note (last import per channel);
- the merchant/FBA split on expand (presentation only);
- a column picker saved per user;
- Excel export (the same function as the screen, so a printed row can't disagree);
- the inactive toggle and banner.

**Verdict per parent (rule order is part of the rule; test the order):**

| # | Verdict | Fires when | Why it's at this position |
|---|---|---|---|
| 1 | **DEAD** | net units ≤ dead_units (2) | First: a 2-unit product showed +505.6% net from a refund reversal |
| 2 | **KILL** | returns ≥ 15% of ≥ 20 units ordered | A product problem that money can't fix |
| — | **DEAD** | no sales (net % is null) | |
| 3 | **KILL** | net % < 0 **and** TACOS > 50% | AND, not OR: a negative margin at low TACOS is a pricing problem |
| 4 | **SURGICAL** | net % > 0 but ≥ 1 size has net < 0 on > 2 units | Kill the losing sizes and keep the rest. Measured: Cheese & Cream Roasted Chana +27.1% overall, one 250 g pack at −52.7% |
| 5 | **SCALE** | net ≥ 25% and TACOS ≤ 30% but rating < 4.0 | Fix the product before spending more |
| 5 | **BEST BET** | net ≥ 25% and TACOS ≤ 30% (rating ≥ 4.0 or unknown) | |
| 6 | **MONITOR** | everything else | |

- The reason text travels with the verdict (e.g. "net −12.3% with 64% TACOS — losing money on ads that
  are buying the sales"), so the owner can check it against Seller Central.
- Sizes get their own verdict with rating = null.
- **Three tabs over the verdicts:** Scale = BEST BET + SCALE; Maintain = MONITOR + SURGICAL (flag "some sizes
  lose money"); Kill or monitor = KILL + DEAD. Every tab renders even at 0. An unknown verdict goes to Maintain.
- **Editable thresholds** with ranges:

  | Threshold | Default | Range |
  |---|---|---|
  | dead_units | 2 | 0–1000 |
  | returns_kill_rate | 0.15 | 0–1 |
  | returns_min_units | 20 | 1–10000 |
  | good_net | 0.25 | 0–5 |
  | good_tacos | 0.30 | 0–5 |
  | kill_tacos | 0.50 | 0–5 |
  | good_rating | 4.0 | 1–5 |

  - Refuse anything out of range, and on read fall back to the default.
  - Group the settings panel by the decision each threshold serves: Scale (good_*), Kill (kill_tacos, returns_*,
    dead_units). Maintain has no number: say so in words.
- **Decision log:** the owner records Scale / Maintain / Kill + a note per parent, with a snapshot of the row.
  A parent with a decision is kept on screen even if inactive.

**Category totals:** sum the parent rows (not a second query) and recompute TACOS and margin. List the
unclassified names (first 8).

**Every margin is before COGS.** Say so on the page.

**Worked checks (test cases):**
- A size: sales 10,000; refunded 500; fees ex-GST 2,800 (GST 504); ads 1,500; Amazon netProceeds
  4,696 (10,000 − 500 − 3,304 − 1,500) → net = 4,696 + 504 = **5,200**; net % **52.0%**; TACOS **15.0%**.
- Merge: Amazon {sales 10,000, net 5,200, ads 1,500} + Flipkart {sales 2,000, fees 600, refunded 0,
  net 1,400, ads null} + website {sales 1,000, fees 250, ads 150, net 600}
  → sales **13,000**; net **7,200**; ad_spend **1,650**; TACOS **12.7%**; net % **55.4%**.
- Verdict order: units 2 with net +505% → DEAD (not BEST BET). Net −5% and TACOS 40% → MONITOR (not KILL).
  Net +30%, TACOS 20%, rating 3.8 → SCALE.

---

## 7. Phase 4: the other Portfolio pages

### 7.1 Repeat customers (Amazon FBA orders)

- **Source:** SP-API report `GET_AMAZON_FULFILLED_SHIPMENTS_DATA_GENERAL`, 30 days per report, daily at 10:00.
  On quota errors, wait 60, 180 and 420 s.
- **Customer key** = HMAC-SHA256(salt, lowercased masked buyer email). The salt is made once and stored with
  the settings. **Never rotate it** (that cuts every customer's history). Never store the email.
- Easy Ship buyers have no key, so they aren't covered. Say so on the page.
- **For window N ∈ {30, 60, 90}**, the cohort is the 30 days ending as_of − N. A customer joins product X's
  cohort on their first X purchase in that period (the anchor). Then:
  - **same**: a later-day order with X within N days;
  - **went_on**: a later-day order with a different product within N days;
  - **came_from**: an earlier-day order with a different product within N days before.
  - A same-day second order is not a repeat. Two products in one order are a basket, not a flow.
- **Brand row:** the anchor is the first purchase of any of the brand's products, and repeat = any later-day order
  of the brand, counted per unique customer (not the sum of rows).
- **Repeat units** (the Brand Analytics measure) = the share of the cohort's units of X (anchor to anchor + N)
  bought by customers who repeated X, including their first purchase.
- A window is unavailable when history doesn't reach period_start − N.
- Percentages are null below **20 buyers**. Show the top 8 flows.
- **Reorder in** = the median days between a customer's orders of the same product (distinct days), shown
  when there are ≥ 20 gaps.

### 7.2 Customer value

- **New customer** = the first order of the brand's products since history began (1 Jan 2026). Early months
  over-count "new"; the page says so.
- **LTV(N), N ∈ {30, 60, 90, 180}** = average paid per customer (ex-GST, after promotions, shipping excluded)
  from the first order through day N. Count a cohort month only when all its customers have had N days, and
  only if every line is priced. Below 20 customers, show null.
- **First product** = the product with the most money in the first order (one per customer, so rows add up).
- **CAC(month)** = (SP + attributed SB spend) × that month's FBA unit share ÷ new FBA customers. Only months
  whose ad days are all held.
- **Payback** = the first day the cumulative average spend reaches CAC (revenue-based, max 180 days).
- Cohort grid: the last 9 months.

### 7.3 Analytics (monthly, from Nov 2024)

- **Source:** Data Kiosk economics with `aggregateBy.date: MONTH` (3 months per query), plus
  `analytics_salesAndTraffic_2024_04_24 salesAndTrafficByAsin` (CHILD, one month per query: sessions,
  page views, Buy Box %, units). Oct 2024 and earlier are refused (Amazon keeps about 2 years). Daily at 09:00:
  the recent months, and traffic until ≥ 90% covered.
- **Periods:** 1, 3, 6 or 12 months ending on a picked month, against the same number of months just before it.
  With too little history before, show no growth (never a short comparison). The month so far is shown
  separately. Growth = (cur − prev) / prev, null with no prev.
- **Growth split per product** (adds up exactly):
  - price = Σ over sizes sold in both periods of (price now − price before) × units now;
  - volume = (kg now − kg before) × last period's ₹/kg (units if any weight is unknown); a launch is all volume;
  - mix = delta − volume − price.
- **Concentration** = the share of sales held by the top 10 products.
- **Traffic:** sessions and page views summed; conversion = units / sessions; Buy Box % weighted by page views.
- Category shares of sales, net and kg. Brand filter. Flag a month whose SB data isn't full ("SP only").

---

## 8. Side by side, then switch off EC2 (owner: "compare first")

**How:**
1. Each phase ships in **shadow**: the Shipments tool computes and stores, the planner runs with
   `PLAN_UPDATE_LIVE=false`, and nobody acts on the new pages yet.
2. A daily **match report** at 21:00 IST (after both 20:30 runs) fetches EC2's figures for the same windows
   and lists every product or SKU that differs beyond tolerance. Where to fetch them:
   - Projections: `/projections` page data or `/projections/download/table.xlsx`;
   - planner: `/shipment/plan-update/latest` + `/shipment/active` (dry run lines);
   - Profit: `/portfolio/download.xlsx` for the same window.
   - EC2 needs a read-only token for this, which the owner sets.
3. Compare like with like: the same window, the same stock reading time (both read at 19:45; note the gap
   between reading times).

**Tolerances (my proposal, owner to confirm):**

| Figure | Passes when |
|---|---|
| Amazon sales, units per size (30 d) | equal, or within 0.5% (Amazon re-posts late) |
| Flipkart / website sales per ASIN | within 1% |
| Net per size | within 2% or ₹50 |
| Verdict per parent | identical for ≥ 95% of parents; every difference explained |
| Ideal FBA, Total to hold per product | within 1% or 1 kg |
| To Ship per size | within 10 units (one rounding step) for ≥ 95% of sizes; plan total within 2% |
| Refusals | the same nights refused, for the same reason |

**Exit, per phase:** 7 days in a row inside tolerance → the owner says yes → switch:
- planner: set `PLAN_UPDATE_LIVE=true` in the Shipments tool and **turn it off on EC2 the same evening**.
  Two live planners would overwrite each other's To Ship.
- Pages: point the team at the new page. EC2's page stays read-only for 2 weeks.

When all four phases have switched over, the owner retires EC2 (backup kept).

---

## 9. Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **A. Data, then planner, then Profit, then the rest** | The ops team gets the planner in ~2 weeks; Profit's harder fee and ad attribution doesn't hold it back | **Chosen (26 Dec)** |
| B. Page by page, Profit first | Profit needs every connector before anything matches; the planner waits weeks | Rejected |
| C. Everything at once | Fewest handovers, but a mismatch can't be traced to a part and nothing switches until all match | Rejected |
| Read numbers from EC2's APIs | Small build, but keeps two apps forever | Rejected: owner chose "compute it there" |

---

## 10. Owner answers (26 Dec 2026)

1. **Roles:** "whoever has the access." Add two permissions to Users & Access → Module Access:
   **Plan unlock / Lock now** and **Edit Projections** (Projections has no time lock). Whichever roles are given them may use them.
   Warehouse roles keep their packing rights as today.
2. **Ratings: port the scraper.** EC2's `app/scraper` (engine, parsers, stealth, http_client) fetches
   each ASIN's amazon.in product page once a day and stores star rating + review count
   (`rating_history`). Port it as a daily job. A failed or blocked page keeps yesterday's figure; it never
   writes `null` over a good one. Guards come before extractors (see `docs/node-port-parser-spike.md`
   if the port is to Node: take `.first()` of every selector, and keep the unavailable-page guard).
3. **Hold rule goes.** Remove Min cartons / Min units and the "held" day state from Shipment Maker;
   release any held day to `submitted` once, at migration.
4. **Tolerances** in section 8 are approved as written.
5. **Website orders: pull Shopify** directly (orders, lines, refunds, tags), plus Shiprocket for
   charges. Don't depend on the Website Shipments module's tables.
6. **The Ads tab stays on EC2 for now.** The Shipments tool still needs the Amazon Ads **reports**
   (read-only, section 4.2) for ACOS, SB attribution and CAC. Bids, rules and negatives stay on EC2.

**Shipment Maker is changed in place (owner, 26 Dec):** the existing FBA Shipment Maker screen
becomes the live plan. Keep its tiles, packing-day cards, tabs (Needs Shipment / Still To Pack / All
Products), downloads and Amazon Upload buttons. Replace "Generate New Plan (Upload CSVs)" with the
nightly update and a "Run plan update" button, plus the lock banner (section 5.3), and add the
columns Target, Have, Reason, Urgent and Cover (days).

**Left to the builder:**
- table and column names beyond those named;
- page layout;
- the language and stack (use the Shipments tool's own);
- how the match report is shown (a page or a daily file).

## 11. Coming next: a central packing plan (being designed)

The owner wants packed stock on the shelf for every channel instead of packing each day to order
(today Easy Ship, website, Flipkart and FBA are all packed daily). The plan is a separate spec, still
being worked out. It will sit on the Shipments tool's existing Inventory ledger (loose kg, packed units,
channel stock-outs). Build Phases 1–2 so they don't rule it out:
- keep the planner's "have" and "to ship" logic in one module that can later read packed shelf stock as
  an input;
- record every packing entry against the Inventory ledger (packed units in, loose kg out), so packed
  stock is countable from day one.

## Appendix: where each rule lives on EC2 (for reading the original)

| Topic | EC2 file |
|---|---|
| Verdicts, size rows, sums, SB split | `app/portfolio/logic.py` |
| Channel merge | `app/portfolio/channels.py`, `channel_store.py` |
| Economics fetch, fee guard | `app/portfolio/economics.py`, `refresh.py` |
| Flipkart / website / Meta rows | `channel_sync/channel_sync.py`; website costs `website_brief/website_brief/model.py` |
| Projections | `app/projections/logic.py`, `service.py`; `docs/projections-formulas.md` |
| Planner | `app/shipment/daily_plan.py`, `plan_update.py`, `lock.py`; spec `docs/superpowers/specs/2026-12-21-daily-fba-packing-plan-design.md` |
| FBA stock | `app/inventory/logic.py` |
| Repeat / value | `app/repeat/logic.py`, `value.py`, `keys.py` |
| Analytics | `app/analytics/logic.py`, `service.py`, `fetch.py` |
| Schedules | `app/scheduler.py` |
