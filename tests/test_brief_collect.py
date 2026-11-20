"""Morning brief: the collector isolates failing sources, history keeps one file per day, and the CLI
never prints values from the env files it loads."""
import json
from datetime import date, timedelta

import pytest

from app.brief import collect as collect_mod
from app.brief import history
from app.brief.__main__ import main

TODAY = date(2026, 11, 20)


@pytest.mark.anyio
async def test_collect_isolates_failing_source():
    async def ok():
        return {"days": []}

    async def bad():
        raise RuntimeError("quota")

    snap = await collect_mod.collect(TODAY, sources={"sales": ok, "ads": bad})
    assert snap["date"] == "2026-11-20"
    assert snap["sections"]["sales"] == {"days": []}
    assert snap["sections"]["ads"] == {"error": "RuntimeError: quota"}


@pytest.mark.anyio
async def test_collect_times_out_slow_source(monkeypatch):
    import asyncio

    monkeypatch.setattr(collect_mod, "SOURCE_TIMEOUT", 0.01)

    async def slow():
        await asyncio.sleep(1)

    snap = await collect_mod.collect(TODAY, sources={"feedback": slow})
    assert snap["sections"]["feedback"]["error"].startswith("TimeoutError")


def test_history_one_entry_per_day(tmp_path):
    history.save(tmp_path, {"date": "2026-11-20", "sections": {"a": 1}}, [])
    history.save(tmp_path, {"date": "2026-11-20", "sections": {"a": 2}}, [{"t": 1}])
    snaps = sorted(tmp_path.glob("snapshot-*.json"))
    assert [p.name for p in snaps] == ["snapshot-2026-11-20.json"]
    assert json.loads(snaps[0].read_text())["sections"] == {"a": 2}
    assert json.loads((tmp_path / "flags-2026-11-20.json").read_text()) == [{"t": 1}]


def test_history_prunes_old(tmp_path):
    old = (TODAY - timedelta(days=40)).isoformat()
    (tmp_path / f"snapshot-{old}.json").write_text("{}")
    (tmp_path / f"flags-{old}.json").write_text("[]")
    history.save(tmp_path, {"date": TODAY.isoformat(), "sections": {}}, [])
    assert not (tmp_path / f"snapshot-{old}.json").exists()
    assert not (tmp_path / f"flags-{old}.json").exists()


def test_load_history_order(tmp_path):
    for n in (0, 1, 3):
        d = (TODAY - timedelta(days=n)).isoformat()
        history.save(tmp_path, {"date": d, "sections": {"n": n}}, [])
    got = history.load_history(tmp_path, before=TODAY)
    assert [h["date"] for h in got] == ["2026-11-19", "2026-11-17"]


def test_cli_does_not_print_env_values(tmp_path, monkeypatch, capsys):
    env = tmp_path / "x.env"
    env.write_text("SHIPROCKET_PASSWORD=zz-secret-zz\r\nSHIPROCKET_EMAIL=ops@example.com\r\n")
    monkeypatch.delenv("SHIPROCKET_PASSWORD", raising=False)
    monkeypatch.delenv("SHIPROCKET_EMAIL", raising=False)

    async def ok():
        return {"days": []}

    async def bad():
        raise RuntimeError("boom")

    monkeypatch.setattr(collect_mod, "live_sources", lambda today, **kw: {"sales": ok, "shiprocket": bad})
    code = main(["--out", str(tmp_path / "out"), "--env-file", str(env)])
    out = capsys.readouterr().out
    assert code == 0
    assert "zz-secret-zz" not in out
    assert "sales: ok" in out and "shiprocket: error" in out
    import os
    assert os.environ["SHIPROCKET_PASSWORD"] == "zz-secret-zz"   # loaded, CR stripped
    assert list((tmp_path / "out").glob("flags-*.json"))


def test_cli_exit_2_when_everything_fails(tmp_path, monkeypatch):
    async def bad():
        raise RuntimeError("down")

    monkeypatch.setattr(collect_mod, "live_sources", lambda today, **kw: {"sales": bad, "ads": bad})
    assert main(["--out", str(tmp_path)]) == 2


@pytest.mark.anyio
async def test_collect_per_area_timeout(monkeypatch):
    import asyncio

    monkeypatch.setattr(collect_mod, "SOURCE_TIMEOUT", 0.01)
    monkeypatch.setattr(collect_mod, "SOURCE_TIMEOUTS", {"ads": 1})

    async def slowish():
        await asyncio.sleep(0.05)
        return {"ok": True}

    snap = await collect_mod.collect(TODAY, sources={"ads": slowish, "sales": slowish})
    assert snap["sections"]["ads"] == {"ok": True}
    assert snap["sections"]["sales"]["error"].startswith("TimeoutError")
