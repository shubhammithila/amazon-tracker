"""Morning brief history on disk (Phase A): one snapshot and one flags file per IST day."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path

KEEP_DAYS = 35
_NAME = re.compile(r"^(snapshot|flags)-(\d{4}-\d{2}-\d{2})\.json$")


def save(dirpath: Path, snapshot: dict, flags: list[dict]) -> None:
    dirpath = Path(dirpath)
    dirpath.mkdir(parents=True, exist_ok=True)
    day = snapshot["date"]
    (dirpath / f"snapshot-{day}.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=1))
    (dirpath / f"flags-{day}.json").write_text(json.dumps(flags, ensure_ascii=False, indent=1))
    cutoff = (date.fromisoformat(day) - timedelta(days=KEEP_DAYS)).isoformat()
    for p in dirpath.iterdir():
        m = _NAME.match(p.name)
        if m and m.group(2) < cutoff:
            p.unlink()


def load_history(dirpath: Path, before: date, days: int = KEEP_DAYS) -> list[dict]:
    """Snapshots strictly before ``before`` and within ``days`` of it, newest first."""
    dirpath = Path(dirpath)
    if not dirpath.exists():
        return []
    lo, hi = (before - timedelta(days=days)).isoformat(), before.isoformat()
    out = []
    for p in dirpath.glob("snapshot-*.json"):
        m = _NAME.match(p.name)
        if m and lo <= m.group(2) < hi:
            out.append(json.loads(p.read_text()))
    return sorted(out, key=lambda s: s["date"], reverse=True)
