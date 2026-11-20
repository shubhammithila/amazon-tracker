"""Morning brief CLI (Phase A): ``python -m app.brief --out DIR [--env-file PATH ...] [--only a,b]``.

Collects today's snapshot, compares it with the history in DIR, writes snapshot-<day>.json and
flags-<day>.json, and prints one line per area. It never prints a value from the env files.
Exit code 0 even when some sources fail; 2 only when every source failed.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path


def _load_env(paths: list[str]) -> None:
    from dotenv import dotenv_values

    for p in paths:
        for k, v in dotenv_values(p).items():
            if k and v is not None and k not in os.environ:
                os.environ[k.strip()] = v.strip().strip("\r")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.brief")
    ap.add_argument("--out", required=True)
    ap.add_argument("--env-file", action="append", default=[])
    ap.add_argument("--only", default="")
    args = ap.parse_args(argv)
    _load_env(args.env_file)

    from app import config, ist
    from app.brief import collect as collect_mod
    from app.brief import history, rules

    config.get_settings.cache_clear()
    today = ist.today()
    only = {a.strip() for a in args.only.split(",") if a.strip()} or None
    snapshot = asyncio.run(collect_mod.collect(today, only=only))
    out = Path(args.out)
    flags = [f.to_dict() for f in rules.evaluate(snapshot, history.load_history(out, before=today))]
    history.save(out, snapshot, flags)
    failed = 0
    for area, sec in snapshot["sections"].items():
        if "error" in sec:
            failed += 1
            print(f"{area}: error ({sec['error'].split(':')[0]})")
        else:
            print(f"{area}: ok")
    counts = {s: sum(1 for f in flags if f["severity"] == s) for s in ("action", "off", "fine")}
    print(f"flags: {counts['action']} action, {counts['off']} off, {counts['fine']} fine -> {out}")
    return 2 if snapshot["sections"] and failed == len(snapshot["sections"]) else 0


if __name__ == "__main__":
    sys.exit(main())
