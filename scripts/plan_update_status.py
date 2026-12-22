"""What the morning brief says about the nightly FBA packing plan. READ-ONLY.

    cd /opt/amazon-tracker && .venv/bin/python scripts/plan_update_status.py [tracker.db]

Prints JSON: the latest run, errors (refused/failed run, no run in 26 h), urgent sizes biggest gap
first, sizes left out (under 10 units, no FBA SKU, not in Projections, inactive, no weight), emergency
unlocks in the last 24 h, and child ASINs whose Amazon parent changed with no family merge recorded
(the cause of "Chana Sattu shown twice"). The database is opened with mode=ro: nothing is written.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta

LEFT_OUT = ("below_10_units", "no_fba_sku", "no_projection", "inactive", "no_weight")
STALE_AFTER = timedelta(hours=26)
PARENT_WINDOW_DAYS = 45


def _ts(value):
    if value is None:
        return None
    return datetime.fromisoformat(str(value).replace(" ", "T"))


def status(db_path: str, *, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        errors: list[str] = []
        run = con.execute("select * from plan_update_run order by id desc limit 1").fetchone()
        run_d = dict(run) if run else None
        if run is None:
            errors.append("The nightly FBA plan update has never run.")
        else:
            when = _ts(run["finished_at"] or run["started_at"])
            if run["status"] in ("refused", "failed"):
                errors.append(f"Last night's plan update {'failed' if run['status'] == 'failed' else 'was refused'}: "
                              f"{run['reason'] or 'no reason recorded'}")
            if when and now - when > STALE_AFTER:
                errors.append(f"The plan update did not run last night (last run {when:%d %b %H:%M} UTC).")

        plan = con.execute("select id from shipment_plans where status = 'active' order by id desc limit 1").fetchone()
        items = []
        if plan is not None:
            items = [dict(r) for r in con.execute(
                "select asin, item, weight, shipment_plan, target_units, have_units, plan_reason, urgent, cover_days "
                "from shipment_plan_items where plan_id = ? and excluded_at is null", (plan["id"],))]
        urgent = [i for i in items if i["urgent"]]
        urgent.sort(key=lambda i: -((i["target_units"] or 0) - (i["have_units"] or 0)))
        left_out = [{"asin": i["asin"], "item": i["item"], "weight": i["weight"], "reason": i["plan_reason"],
                     "have_units": i["have_units"]} for i in items if i["plan_reason"] in LEFT_OUT]

        unlocks = [dict(r) for r in con.execute(
            "select started_at, ends_at, reason, started_by from plan_lock_override where started_at >= ? "
            "order by started_at", (str(now - timedelta(hours=24)),))]

        since = (now - timedelta(days=PARENT_WINDOW_DAYS)).strftime("%Y-%m-%d")
        merged = {r[0] for r in con.execute("select child_asin from family_merge")}
        history: dict[str, list[tuple[str, str]]] = {}
        for r in con.execute("select child_asin, day, parent_asin from economics_daily where day >= ? and "
                             "parent_asin is not null and parent_asin != '' order by child_asin, day", (since,)):
            history.setdefault(r[0], []).append((r[1], r[2]))
        parent_changes = []
        for child, seen in sorted(history.items()):
            parents = list(dict.fromkeys(p for _, p in seen))
            if len(parents) > 1 and child not in merged:
                parent_changes.append({"asin": child, "from": parents[-2], "to": parents[-1],
                                       "since": next(d for d, p in seen if p == parents[-1])})
        return {"run": run_d, "errors": errors,
                "urgent": [{k: i[k] for k in ("asin", "item", "weight", "target_units", "have_units",
                                              "shipment_plan", "cover_days")} for i in urgent],
                "left_out": left_out, "unlocks": unlocks, "parent_changes": parent_changes}
    finally:
        con.close()


if __name__ == "__main__":
    print(json.dumps(status(sys.argv[1] if len(sys.argv) > 1 else "tracker.db"), indent=1, default=str))
