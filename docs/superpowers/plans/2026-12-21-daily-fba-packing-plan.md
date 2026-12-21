# Daily FBA Packing Plan Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (the owner's CLAUDE.md forbids subagents; execute inline). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Shipment tab's active plan updates its To Ship quantities by itself every evening from Projections' Ideal FBA and live FBA stock. Plan edits are locked 9 am–7 pm, and a split ASIN can be merged back into its family everywhere.

**Architecture:**
- A pure function computes per-ASIN targets from Projections rows, 30-day size sales and "have" units.
- A job writes them onto the one active plan in place, with refusals and a run record.
- A small lock module guards plan and Projections writes behind a time window plus an owner override.
- A single `family_of` mapping is applied wherever children are grouped into parents.

**Tech Stack:** FastAPI, SQLAlchemy async + SQLite (WAL), Alembic, APScheduler, Jinja templates + vanilla JS, pytest (`.venv/bin/python -m pytest -q`).

**Spec:** `docs/superpowers/specs/2026-12-21-daily-fba-packing-plan-design.md`

## Global Constraints

- All schedules and the lock window are IST. The box runs UTC: convert with `app.ist.utc_hhmm`, and read the clock through `app.ist.now()` so tests can freeze it.
- Lock window: **09:00 ≤ IST time < 19:00**, every day. Locked writes return **HTTP 423** with the message `Locked 9 am–7 pm. Use Emergency unlock if needed.`
- Emergency unlock: role `admin` only, a reason is required, it lasts **30 minutes**, and it is logged.
- Jobs: FBA stock **19:45 IST** (in addition to 07:45), plan update **20:30 IST**.
- Refusals: no `done` stock run younger than **2 h**; the run is `refused`; Projections fails to build; the total units change more than **±50%** against the previous run (setting `plan_update_max_change_pct = 50`).
- Exclusion: fewer than **10** net units in the last 30 days (all channels of the ASIN), unless force-included; MRP sheet Active = N; no known weight; no FBA SKU.
- Force-included size with no 30-day sales: floor share = **10 units' worth** (`FORCE_INCLUDE_FLOOR_UNITS = 10`).
- Rounding: only `app.shipment.logic.round_to_10` (never builtin `round`).
- The nightly job never creates days, deletes or excludes rows, closes or finalises plans. It only updates or inserts plan items, and creates an active plan only when none exists.
- Category order: **1 Sattu, 2 Chana, 3 Flours, 4 Staples, 5 Misc, 6 Seeds**; brand rank keeps Howrah after Mithila.
- Seed merges (spec 7.1): `B0DK1LJ3N3 → B0DR322QYG`, `B0CWGY2LCP → B0DR322QYG`.
- Tests never reach Amazon (`conftest.no_live_inventory`). Every new table comes from an Alembic migration whose `down_revision` is the current head (`alembic heads`).
- UI work: invoke `emil:emil-design-eng` before writing the banner, button and column markup (owner's CLAUDE.md).

## Review Focus

1. **A packed day confirmed to Amazon AFTER the 19:45 stock read**: it must still be subtracted, or those boxes get planned twice. Pinned in Task 6 (`test_have_counts_days_confirmed_after_the_stock_read`).
2. **The clock exactly at 09:00 and 19:00 IST, and an unlock that expired a second ago**: locked at 09:00:00, unlocked at 19:00:00, and an expired override doesn't unlock. Pinned in Task 4.
3. **A product whose eligible sizes all drop out** (all < 10 units): its rows go to To Ship 0 with reason `below_10_units`. They are not deleted, and other products are unaffected. Pinned in Task 6.
4. **A category that a stored owner override had set to 5 (Seeds) before the renumbering**: it must still read as Seeds (now 6) after migration. Pinned in Task 3.
5. **Two runs on the same night** (the 20:30 job plus a "Run now"): the second must not compare against itself for the ±50% check. It compares against the last run that wrote. Pinned in Task 7.

---

### Task 1: Family merge link

**Files:**
- Create: `app/portfolio/merges.py`, `alembic/versions/a1d5f0c3b7e2_family_merge.py`, `tests/test_family_merge.py`
- Modify: `app/models.py` (new `FamilyMerge`), `app/portfolio/logic.py:1141` (`portfolio(...)` gains `merges`), `app/routers/portfolio.py:166` (pass merges), `app/portfolio/repository.py:930` (`parent_of_children` applies merges), `app/routers/projections.py` (merge CRUD routes), `templates/` Projections page (merge list section)

**Interfaces:**
- Produces:
  - `FamilyMerge(child_asin: str unique, family_parent_asin: str, note: str|None, created_at, created_by)`;
  - `async merges.load(db) -> dict[str, str]`;
  - `merges.family_of(child: str, parent: str|None, merges: dict[str,str]) -> str`, which returns the merge target, else `parent or child`;
  - `portfolio(..., merges: dict[str,str] | None = None)`;
  - `parent_of_children(db)` now returns merged parents;
  - routes `GET /projections/merges`, `POST /projections/merges {child_asin, family_parent_asin, note}`, `DELETE /projections/merges/{child_asin}`, all `require_admin`.

- [ ] **Step 1: Write failing tests** in `tests/test_family_merge.py`:
  - `test_family_of_prefers_merge`: `family_of("B0DK1LJ3N3","B0DK1LJ3N3",{"B0DK1LJ3N3":"B0DR322QYG"}) == "B0DR322QYG"`; `family_of("X","P",{}) == "P"`; `family_of("X",None,{}) == "X"`.
  - `test_split_child_rejoins_its_family_row`: econ rows B0CWGXYLT6 (parent B0DR322QYG) + B0DK1LJ3N3 (parent B0DK1LJ3N3) passed to `portfolio(..., merges={"B0DK1LJ3N3":"B0DR322QYG"})` give exactly one parent row `B0DR322QYG` with both sizes.
  - `test_stock_follows_the_merge`: `parent_of_children` returns `B0DR322QYG` for B0DK1LJ3N3 after a merge row exists, even when every stored day says parent = itself.
  - `test_migration_seeds_chana_merges`: after `alembic upgrade head` on an empty DB, both seed rows exist.
  - `test_no_parent_grouping_outside_family_of`: greps `app/` for `size["parent_asin"] or size["asin"]` and finds it only inside `merges.family_of` call sites (the source-assert pattern used in `tests/test_*` mutate checks).
- [ ] **Step 2:** Run `.venv/bin/python -m pytest -q tests/test_family_merge.py`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement the model, migration (with seed inserts), `merges.py`, and the two call-site changes. Flavour keys still win over merges: the order is `flavour_keys.get(asin) or family_of(asin, size["parent_asin"], merges)`.
- [ ] **Step 4:** Add the routes plus a "Merged families" list on the Projections page: child, family, note, remove, and an add form with two ASIN inputs. Invalidate the Projections/Profit 5-minute cache on change (bump the version key used by `_attach_stock`).
- [ ] **Step 5:** Run `.venv/bin/python -m pytest -q`. Expected: all pass.
- [ ] **Step 6:** Commit `feat(portfolio): merge a split ASIN back into its family everywhere`.

### Task 2: Per-product markup

**Files:**
- Create: `alembic/versions/b2e6a1d4c8f3_projection_row_markup.py`, `tests/test_projections_markup.py`
- Modify: `app/models.py` (`ProjectionRow.stock_markup = Column(Numeric(3,1))`), `app/projections/logic.py:40,157` (EDITABLE, `compute`), `app/projections/service.py`, Projections template (Markup column in the lead-times group; remove the Settings markup box)

**Interfaces:**
- Produces: `logic.EDITABLE` includes `"stock_markup"`; `compute(row, settings)` reads `row["stock_markup"]`, falling back to `settings["stock_markup"]`. The per-row range is (1.0, 5.0), the same as `SETTING_RANGES["stock_markup"]`.

- [ ] **Step 1: Failing tests:**
  - `test_row_markup_overrides_setting`: same row, `stock_markup=2.0`, settings 1.5 → `ideal_fba` doubles vs markup 1.0.
  - `test_missing_row_markup_uses_setting`.
  - `test_markup_out_of_range_rejected` (0.9 and 5.1 → validation error from the save route, nothing written).
  - `test_migration_copies_current_markup_to_every_row`: stored setting 1.5, 3 rows → all 1.5.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. The migration fills `stock_markup` from the stored `projection_blend` setting (default 1.5). The Settings bar no longer renders or accepts `stock_markup` (POST `/projections/settings` ignores it).
- [ ] **Step 4:** Run the full suite. Expected: pass.
- [ ] **Step 5:** Commit `feat(projections): markup is set per product`.

### Task 3: Category order Sattu, Chana, Flours, Staples, Misc, Seeds

**Files:**
- Create: `alembic/versions/c3f7b2e5d9a4_category_order_staples_misc_seeds.py`, `tests/test_category_order.py`
- Modify: `app/shipment/logic.py:65-95` (`CATEGORY_LABELS`, `CATEGORY_RULES` priorities: seeds rule → 6, `DEFAULT_CATEGORY` → 5), `app/portfolio/logic.category_of` order if it keeps its own list, and any template label lists

**Interfaces:**
- Produces: `CATEGORY_LABELS == {1:"Sattu",2:"Chana",3:"Flours",4:"Staples",5:"Misc",6:"Seeds"}`.

- [ ] **Step 1: Failing tests:**
  - `test_labels_and_order`: the dict above.
  - `test_unmatched_is_misc`: `category_for("Makhana") == 5`.
  - `test_seed_is_last_category`: `category_for("Flax Seeds") == 6`.
  - `test_migration_swaps_stored_5_and_6`: rows with priority 5 → 6 and 6 → 5, for keyword and manual sources alike.
  - `test_howrah_after_all_mithila`: plan items sorted by `load_plan_items` put every HF row after every MF row.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. The migration does `UPDATE product_categories SET priority = CASE priority WHEN 5 THEN 6 WHEN 6 THEN 5 ELSE priority END`, and the downgrade does the same swap.
- [ ] **Step 4:** Run the full suite. Fix only the tests that pinned the old labels, and say so in the commit.
- [ ] **Step 5:** Commit `feat(shipment): category order Sattu, Chana, Flours, Staples, Misc, Seeds`.

### Task 4: Office-hours lock and emergency unlock

**Files:**
- Create: `app/shipment/lock.py`, `alembic/versions/d4a8c3f6e0b5_plan_lock_override.py`, `tests/test_plan_lock.py`
- Modify:
  - `app/models.py` (`PlanLockOverride(id, started_at, ends_at, reason, started_by, ended_at)`);
  - `app/routers/shipment.py`: add `Depends(lock.require_unlocked)` to `POST /generate`, `POST /items`, `DELETE /plan/{id}`, `POST /plan/{id}/finalise`, `POST /plan/{id}/close`, `POST /plan/{id}/items/exclude`, the force-include route (Task 7);
  - `app/routers/projections.py`: `POST /save`, `POST /settings`, merge POST/DELETE;
  - base template (banner).

**Interfaces:**
- Produces:
  - `lock.in_locked_window(now_ist: datetime) -> bool`;
  - `async lock.active_override(db, now_utc) -> PlanLockOverride|None`;
  - `async lock.state(db) -> {"locked": bool, "window": "09:00–19:00", "override_ends_at": iso|None}`;
  - FastAPI dependency `async lock.require_unlocked(db=Depends(get_db))`, which raises 423 when locked with no live override;
  - routes `GET /shipment/lock` (any signed-in) and `POST /shipment/emergency-unlock {reason}` (`require_admin`; 400 on empty reason; 409 if one is already live).
- Not locked (warehouse work): packing save/submit/verify/reopen/release, approve-over-pack, `/categories`, amazon-shipment/*, invoice-payload, attach-invoice, downloads, `/projections/refresh-stock`.

- [ ] **Step 1: Failing tests:**
  - `test_window_edges`: 08:59:59 False, 09:00:00 True, 18:59:59 True, 19:00:00 False.
  - `test_locked_write_returns_423_with_message`: frozen 11:00 IST → POST `/shipment/items` returns 423 and the exact message.
  - `test_unlock_opens_30_minutes`: unlock at 11:00 → write OK at 11:29:59, 423 at 11:30:00.
  - `test_unlock_needs_reason_and_admin`: empty reason → 400; ops role → 403.
  - `test_packing_not_locked`: POST `/shipment/packing/{date}` works at 11:00.
  - `test_projections_save_locked`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. The banner shows "Plan locked until 7 pm" during the window, and a countdown "Emergency unlock: 23 min left, reason: …" when an override is live. The owner sees an **Emergency unlock** button that opens a reason prompt.
- [ ] **Step 4:** Run the full suite. Expected: pass. (Existing write tests freeze `ist.now()` to 20:00 in a shared fixture, `unlocked_clock`; add it to `conftest.py`.)
- [ ] **Step 5:** Commit `feat(shipment): plan edits locked 9 am–7 pm with an owner emergency unlock`.

### Task 5: Remove the hold rule

**Files:**
- Create: `alembic/versions/e5b9d4a7f1c6_release_held_days.py`, `tests/test_no_hold_rule.py`
- Modify:
  - `app/routers/shipment.py:2469-2526` (submit no longer calls `is_held`; the day goes to `submitted`);
  - `:1706-1745` (delete the thresholds route);
  - `:497-511` (drop min_cartons/min_units and `carry_over` threshold args from the payload);
  - `app/shipment/logic.py:614-652` (delete `is_held`, `hold_reason`; `carry_over` drops its floor params);
  - templates (remove the threshold inputs and held badges).
- Leave the model columns `min_cartons`, `min_units`, `hold_reason` unread, the project's habit for retired columns.

- [ ] **Step 1: Failing tests:**
  - `test_small_day_submits_without_hold`: 3 cartons / 40 units → status `submitted`.
  - `test_migration_releases_held_days`: `held` → `submitted`, with `hold_reason` kept.
  - `test_thresholds_route_gone`: PATCH returns 404 or 405.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. Delete or rewrite the old hold tests in `tests/test_shipment_*`, and list them in the commit message with the reason "hold rule removed, owner 21 Dec".
- [ ] **Step 4:** Run the full suite. Expected: pass.
- [ ] **Step 5:** Commit `feat(shipment): remove the carton/unit hold rule`.

### Task 6: Daily target computation (pure)

**Files:**
- Create: `app/shipment/daily_plan.py`, `tests/test_daily_plan_logic.py`

**Interfaces:**
- Consumes: Projections rows from `projections.service.build(db)` (each with `parent_asin`, `ideal_fba` kg, `lead_total`) and their sizes from the same `_dashboard` 30-day payload (each size: `asin`, `weight` kg, `units_30d`, `active`).
- Produces:
  - `@dataclass Line(asin, parent_asin, target_units:int, have_units:int, share:float, to_ship:int, reason:str, urgent:bool, cover_days:float|None)`;
  - `compute(products: list[dict], have: dict[str,int], fba_skus: dict[str,str], force: set[str]) -> list[Line]`;
  - `have_units(fba_held: dict[str,int], days: list, stock_read_at: datetime) -> dict[str,int]`.
- Reasons: `ok`, `force_included`, `below_10_units`, `inactive`, `no_weight`, `no_fba_sku`, `no_projection`.

- [ ] **Step 1: Failing tests** (exact values):
  - `test_split_by_30_day_kg_share`: product ideal_fba 300 kg; sizes 500 g (120 units = 60 kg) and 1 kg (240 units = 240 kg); have 0 → targets 500 g = 300 × 60/300 / 0.5 = **120**, 1 kg = 300 × 240/300 / 1 = **240**; to_ship 120 and 240.
  - `test_have_is_subtracted_and_rounded`: target 240, have 197 → to_ship `round_to_10(43)` = **40**; target 240, have 236 → **10** (a real need never rounds to 0, per `round_to_10`).
  - `test_overstock_is_zero`: have 300 > target 240 → to_ship 0, reason `ok`.
  - `test_below_10_units_excluded_and_reshared`: a 3rd size with 9 units gets reason `below_10_units` and to_ship 0. The other two still split 100% of the target.
  - `test_force_include_gets_floor_share`: a forced size with 0 sales counts 10 units × weight in the share denominator, reason `force_included`.
  - `test_all_sizes_out_gives_zero_rows`: Review Focus 3.
  - `test_no_projection`: ideal_fba None → every size 0, reason `no_projection`.
  - `test_no_fba_sku_listed_not_dropped`: reason `no_fba_sku`, to_ship 0, still returned.
  - `test_urgent_when_cover_below_lead`: lead_total 22, have 100, 30-day 300 units → cover 10 days → urgent True. With have 300 → cover 30 → False.
  - `test_have_counts_uninvoiced_days`: days open/submitted/verified with no invoice_id add their packed units.
  - `test_have_counts_days_confirmed_after_the_stock_read`: an invoiced day with `shipment_confirmed_at` later than `stock_read_at` is added. One confirmed earlier is not. One invoiced with `shipment_confirmed_at` NULL (pre-existing) is not.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement `compute` and `have_units` as pure functions with no DB or clock. Use `logic.packed_units_by_asin`-style per-day sums via `logic.units_by_asin(days)`.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit `feat(shipment): daily FBA targets from Ideal FBA and 30-day size share`.

### Task 7: Plan update job, run record, force include, refusals

**Files:**
- Create: `app/shipment/plan_update.py`, `alembic/versions/f6c0e5b8a2d7_plan_update_run.py`, `tests/test_plan_update_job.py`
- Modify:
  - `app/models.py`: `PlanUpdateRun(id, started_at, finished_at, status ok|refused|failed, reason, stock_refresh_id, rows_changed, total_before, total_after, dry, source nightly|manual, forced)`; `PlanForceInclude(asin unique, created_at, created_by)`; on `ShipmentPlanItem` add `target_units`, `have_units`, `share`, `plan_reason`, `urgent` (Boolean, default False), `cover_days`, `updated_at`, `updated_by`; on `ShipmentDay` add `shipment_confirmed_at`.
  - `app/routers/shipment.py`: `/amazon-shipment/confirm` stamps `shipment_confirmed_at`; new routes `GET /shipment/plan-update/latest`, `POST /shipment/plan-update/run {force:bool, dry:bool}` (admin + `require_unlocked`), `POST|DELETE /shipment/force-include/{asin}` (admin + `require_unlocked`); the To Ship edit route records `updated_by`.
  - `app/shipment/repository.py:load_plan_items` ORDER BY: … product, **urgent DESC**, weight, ASIN.

**Interfaces:**
- Consumes: `daily_plan.compute`, `daily_plan.have_units`, `inventory.repository.latest_good(db)` + `rows_for`, `projections.service.build`, `merges.load` (through `build`), `catalogue.load_catalogue()` for fba_sku fallbacks.
- Produces: `async plan_update.run(db, *, source: str, force: bool = False, dry: bool = False) -> dict` with keys `status, reason, rows_changed, total_before, total_after, lines`.

- [ ] **Step 1: Failing tests:**
  - `test_updates_active_plan_in_place`: the plan id is unchanged, `shipment_plan` is set to the computed to_ship, `updated_by == "nightly"`, and no `ShipmentDay`/packing rows are touched (count before == after).
  - `test_inserts_new_eligible_size_and_zeroes_dropped_one`: the dropped row stays with `shipment_plan = 0` and `excluded_at` NULL.
  - `test_creates_active_plan_only_when_none`.
  - `test_refuses_without_fresh_stock`: newest `done` run is 3 h old → status `refused`, nothing written.
  - `test_refuses_refused_stock_run`.
  - `test_refuses_over_50_percent_change_unless_forced`: previous total 1,000, new 1,600 → refused; `force=True` → ok.
  - `test_second_run_compares_to_last_writing_run` (Review Focus 5): the baseline is the `total_after` of the last run with status `ok` and `dry` False. A refused run or a dry run in between never becomes the baseline.
  - `test_dry_run_writes_only_the_run_record`.
  - `test_force_include_persists_across_runs`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement `run` in one transaction: read → compute → compare → write items + run row → commit. Any exception records `failed` with the message and writes no items.
- [ ] **Step 4:** Run the full suite. Expected: pass.
- [ ] **Step 5:** Commit `feat(shipment): nightly plan update writes the active plan in place`.

### Task 8: Schedules and the Shipment screen

**Files:**
- Modify:
  - `app/scheduler.py:259,607-616`: add `FBA_INVENTORY_EVENING_IST = (19, 45)` registered as job id `fba_inventory_refresh_evening`, and `PLAN_UPDATE_IST = (20, 30)` → `scheduled_plan_update()`. At 20:30, if the latest good run is older than 2 h, it first calls `inventory_refresh.run("plan_update")` once. Both use the same flag pair as `fba_inventory_refresh`.
  - Shipment templates/JS: columns **Target**, **Have**, **Reason**, an **Urgent** tag; the line "Last updated by the 20:30 run on <date> / by <user> at <time>"; a Force include toggle per row; a "Run plan update now" button visible only while an unlock is live.
- Test: `tests/test_plan_update_schedule.py`

- [ ] **Step 1: Failing tests:**
  - `test_jobs_registered_at_ist_times`: the scheduler has `fba_inventory_refresh_evening` at UTC 14:15 and `plan_update` at UTC 15:00.
  - `test_plan_update_rereads_stale_stock_once` (patched `inventory_refresh.run` called exactly once when the latest good run is 3 h old, zero times when 30 min old).
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement the scheduler changes, then the screen. Invoke `emil:emil-design-eng` first for the tag, toggle and banner states.
- [ ] **Step 4:** Run the full suite. Then `.venv/bin/uvicorn app.main:app --port 8000` and check the Shipment and Projections pages in the browser preview: the lock banner at a frozen 11:00, the markup column, the merge list, and the target/have/reason columns.
- [ ] **Step 5:** Commit `feat(shipment): 19:45 stock read, 20:30 plan update, and the plan columns on screen`.

### Task 9: Morning brief section and status script

**Files:**
- Create: `scripts/plan_update_status.py` (read-only; prints JSON of the latest run, its refusal reason, urgent lines biggest gap first, `below_10_units` lines, `no_fba_sku`/`no_projection` lines, unlocks in the last 24 h, and ASINs whose reported parent differs from their stored earlier parent and have no merge row), `tests/test_plan_update_status.py`
- Modify (outside the repo, not committed): `~/.claude/scheduled-tasks/morning-brief/SKILL.md`. New step 1g: run it over ssh (`cd /opt/amazon-tracker && .venv/bin/python scripts/plan_update_status.py`), always its own "FBA packing plan" section; errors go to the top of Needs action.

- [ ] **Step 1: Failing test** `test_status_json_shape`: keys `run`, `errors`, `urgent`, `left_out`, `unlocks`, `parent_changes`. A refused run appears in `errors`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement it; it opens the DB read-only (`mode=ro` URI).
- [ ] **Step 4:** Run. Expected: PASS. Then edit SKILL.md.
- [ ] **Step 5:** Commit `feat(brief): FBA packing plan status for the morning brief`.

### Task 10: Deploy, dry run, first live night

- [ ] **Step 1:** Full suite green locally: `.venv/bin/python -m pytest -q`.
- [ ] **Step 2:** Show Shubham the branch diff summary and get his OK to deploy (production change).
- [ ] **Step 3:** Outside 9 am–7 pm, on the server: `cd /opt/amazon-tracker && bash deploy/update-ec2.sh`. This backs up, pulls and restarts; answer `y` to the `hsn_master.json` stash. Then `.venv/bin/alembic upgrade head` if the script doesn't run it.
- [ ] **Step 4:** On the server, `POST /shipment/plan-update/run {"dry": true}` (or `python -c` calling `plan_update.run(dry=True)`). Write the before/after per ASIN to `reports/plan_update_dry_<date>.xlsx` and show Shubham the biggest changes.
- [ ] **Step 5:** With his OK, let the 20:30 job run live. Next morning, check the run record and the brief section.
