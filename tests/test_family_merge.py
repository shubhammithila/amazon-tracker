"""A split ASIN can be merged back into its product family, everywhere (21 Dec 2026).

Asked for as *"Chana sattu is showing twice because of the split. fix it. everywhere in profit and
other tabs as well."* Measured on production: after the 15 Dec split Amazon re-reported the Chana
Sattu 1 kg (B0DK1LJ3N3) with ITSELF as parent on every day, so the Profit tab made it a second
"Chana Sattu" row, while its FBA stock still went to the old family B0DR322QYG. One row read 0 kg in
FBA and "To purchase 1,147 kg".
"""
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.models import EconomicsDaily, FamilyMerge
from app.portfolio import logic, merges
from app.portfolio import repository as pf_repo

pytestmark = pytest.mark.regression
REPO = Path(__file__).resolve().parent.parent

CAT = {"B0CWGXYLT6": {"name": "Chana Sattu", "brand": "Mithila Foods", "weight": 0.5},
       "B0DK1LJ3N3": {"name": "Chana Sattu", "brand": "Mithila Foods", "weight": 1.0}}


def _row(child, parent, sales):
    return {"parentAsin": parent, "childAsin": child,
            "sales": {"orderedProductSales": {"amount": sales}, "unitsOrdered": 10,
                      "netUnitsSold": 10, "refundedProductSales": {"amount": 0}},
            "fees": [], "ads": [], "netProceeds": {"total": {"amount": sales / 3}}}


def test_family_of_prefers_merge():
    m = {"B0DK1LJ3N3": "B0DR322QYG"}
    assert merges.family_of("B0DK1LJ3N3", "B0DK1LJ3N3", m) == "B0DR322QYG"
    assert merges.family_of("X", "P", {}) == "P"
    assert merges.family_of("X", None, {}) == "X"
    assert merges.family_of("X", "", {}) == "X"


def test_split_child_rejoins_its_family_row():
    rows = [_row("B0CWGXYLT6", "B0DR322QYG", 200), _row("B0DK1LJ3N3", "B0DK1LJ3N3", 300)]
    ratings = {a: {"rating": 4.2, "rating_count": 10, "scraped_at": "2026-12-01"} for a in CAT}
    unmerged = logic.portfolio(rows, CAT, ratings, {})["parents"]
    assert len(unmerged) == 2  # the bug, reproduced
    merged = logic.portfolio(rows, CAT, ratings, {}, merges={"B0DK1LJ3N3": "B0DR322QYG"})["parents"]
    assert [p["parent_asin"] for p in merged] == ["B0DR322QYG"]
    assert {s["asin"] for s in merged[0]["sizes"]} == {"B0CWGXYLT6", "B0DK1LJ3N3"}


@pytest.mark.anyio
async def test_stock_follows_the_merge(db):
    for day in ("2026-12-19", "2026-12-20"):
        db.add(EconomicsDaily(day=day, child_asin="B0DK1LJ3N3", seller_sku="",
                              parent_asin="B0DK1LJ3N3"))
    db.add(FamilyMerge(child_asin="B0DK1LJ3N3", family_parent_asin="B0DR322QYG"))
    await db.commit()
    assert (await pf_repo.parent_of_children(db))["B0DK1LJ3N3"] == "B0DR322QYG"
    assert await merges.load(db) == {"B0DK1LJ3N3": "B0DR322QYG"}


def test_migration_seeds_chana_merges(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config

    db_file = tmp_path / "m.db"
    url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    import app.config
    app.config.get_settings.cache_clear()
    try:
        cfg = Config(str(REPO / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO / "alembic"))
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "head")
        eng = create_engine(url)
        with eng.connect() as conn:
            got = dict(conn.execute(text("select child_asin, family_parent_asin from family_merge")).all())
        eng.dispose()
    finally:
        app.config.get_settings.cache_clear()
    assert got == {"B0DK1LJ3N3": "B0DR322QYG", "B0CWGY2LCP": "B0DR322QYG"}


def test_no_parent_grouping_outside_family_of():
    """The one grouping line must go through family_of, or a merge applies in one tab only."""
    src = (REPO / "app" / "portfolio" / "logic.py").read_text(encoding="utf-8")
    assert 'size["parent_asin"] or size["asin"]' not in src
    assert "merges_mod.family_of(" in src or "family_of(" in src


@pytest.mark.anyio
async def test_merge_routes_add_list_and_remove(auth_client):
    r = await auth_client.post("/projections/merges", json={
        "child_asin": "b0xxxxxxx1", "family_parent_asin": "B0YYYYYYY2", "note": "split"})
    assert r.status_code == 200, r.text
    listed = (await auth_client.get("/projections/merges")).json()["merges"]
    assert {"child_asin": "B0XXXXXXX1", "family_parent_asin": "B0YYYYYYY2"}.items() <= listed[0].items()
    assert (await auth_client.delete("/projections/merges/B0XXXXXXX1")).status_code == 200
    assert (await auth_client.get("/projections/merges")).json()["merges"] == []


@pytest.mark.anyio
async def test_merge_route_refuses_bad_asin_and_self(auth_client):
    bad = await auth_client.post("/projections/merges", json={"child_asin": "nope", "family_parent_asin": "B0YYYYYYY2"})
    same = await auth_client.post("/projections/merges", json={"child_asin": "B0YYYYYYY2", "family_parent_asin": "B0YYYYYYY2"})
    assert bad.status_code == 400 and same.status_code == 400


@pytest.mark.anyio
async def test_merge_routes_are_owner_only(ops_client):
    r = await ops_client.post("/projections/merges", json={"child_asin": "B0XXXXXXX1", "family_parent_asin": "B0YYYYYYY2"})
    assert r.status_code in (302, 303, 401, 403)
