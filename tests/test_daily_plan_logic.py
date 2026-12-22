"""The nightly FBA plan's arithmetic (spec 7.3 steps 1-6, 7.4 urgency). Pure: no DB, no clock."""
from datetime import datetime

from app.shipment import daily_plan as dp

P = "B0PARENT01"
S500, S1K, S2K = "B0SIZE0500", "B0SIZE1000", "B0SIZE2000"
SKUS = {S500: "SKU-500", S1K: "SKU-1K", S2K: "SKU-2K"}


def _size(asin, weight, units, active=True):
    return {"asin": asin, "weight": weight, "units_30d": units, "active": active}


def _product(ideal=300.0, lead=22, sizes=None):
    return {"parent_asin": P, "ideal_fba": ideal, "lead_total": lead,
            "sizes": sizes if sizes is not None else [_size(S500, 0.5, 120), _size(S1K, 1.0, 240)]}


def _by(lines):
    return {l.asin: l for l in lines}


def test_split_by_30_day_kg_share():
    got = _by(dp.compute([_product()], {}, SKUS, set()))
    assert (got[S500].target_units, got[S500].to_ship) == (120, 120)
    assert (got[S1K].target_units, got[S1K].to_ship) == (240, 240)
    assert round(got[S500].share, 3) == 0.2 and round(got[S1K].share, 3) == 0.8
    assert got[S500].reason == got[S1K].reason == "ok"
    assert got[S1K].parent_asin == P


def test_have_is_subtracted_and_rounded():
    got = _by(dp.compute([_product()], {S1K: 197}, SKUS, set()))
    assert got[S1K].have_units == 197 and got[S1K].to_ship == 40
    got = _by(dp.compute([_product()], {S1K: 236}, SKUS, set()))
    assert got[S1K].to_ship == 10


def test_overstock_is_zero():
    got = _by(dp.compute([_product()], {S1K: 300}, SKUS, set()))
    assert got[S1K].to_ship == 0 and got[S1K].reason == "ok"


def test_below_10_units_excluded_and_reshared():
    sizes = [_size(S500, 0.5, 120), _size(S1K, 1.0, 240), _size(S2K, 2.0, 9)]
    got = _by(dp.compute([_product(sizes=sizes)], {}, SKUS, set()))
    assert got[S2K].reason == "below_10_units" and got[S2K].to_ship == 0
    assert (got[S500].target_units, got[S1K].target_units) == (120, 240)
    assert round(got[S500].share + got[S1K].share, 6) == 1.0


def test_force_include_gets_floor_share():
    sizes = [_size(S500, 0.5, 120), _size(S1K, 1.0, 240), _size(S2K, 2.0, 0)]
    got = _by(dp.compute([_product(sizes=sizes)], {}, SKUS, {S2K}))
    # denominator 60 + 240 + 10 units x 2 kg = 320 kg
    assert got[S2K].reason == "force_included"
    assert round(got[S2K].share, 4) == round(20 / 320, 4)
    assert got[S2K].target_units == round(300 * 20 / 320 / 2.0)
    assert got[S1K].target_units == round(300 * 240 / 320)


def test_all_sizes_out_gives_zero_rows():
    sizes = [_size(S500, 0.5, 4), _size(S1K, 1.0, 9)]
    other = {"parent_asin": "B0OTHER001", "ideal_fba": 50.0, "lead_total": 22,
             "sizes": [_size("B0OTHERSZ1", 1.0, 100)]}
    lines = dp.compute([_product(sizes=sizes), other], {}, {**SKUS, "B0OTHERSZ1": "O-1"}, set())
    got = _by(lines)
    assert [got[a].reason for a in (S500, S1K)] == ["below_10_units"] * 2
    assert got[S500].to_ship == got[S1K].to_ship == 0
    assert got["B0OTHERSZ1"].target_units == 50 and got["B0OTHERSZ1"].reason == "ok"


def test_no_projection():
    got = _by(dp.compute([_product(ideal=None)], {}, SKUS, set()))
    assert {l.reason for l in got.values()} == {"no_projection"}
    assert {l.to_ship for l in got.values()} == {0}


def test_no_fba_sku_listed_not_dropped():
    got = _by(dp.compute([_product()], {}, {S500: "SKU-500"}, set()))
    assert got[S1K].reason == "no_fba_sku" and got[S1K].to_ship == 0
    assert got[S500].target_units == 600  # the whole 300 kg now sits on the only FBA size


def test_inactive_and_no_weight():
    sizes = [_size(S500, 0.5, 120, active=False), _size(S1K, None, 240), _size(S2K, 2.0, 50)]
    got = _by(dp.compute([_product(sizes=sizes)], {}, SKUS, set()))
    assert got[S500].reason == "inactive" and got[S1K].reason == "no_weight"
    assert got[S2K].target_units == 150


def test_urgent_when_cover_below_lead():
    sizes = [_size(S1K, 1.0, 300)]
    got = _by(dp.compute([_product(ideal=1000.0, sizes=sizes)], {S1K: 100}, SKUS, set()))
    assert got[S1K].cover_days == 10 and got[S1K].urgent is True
    got = _by(dp.compute([_product(ideal=1000.0, sizes=sizes)], {S1K: 300}, SKUS, set()))
    assert got[S1K].cover_days == 30 and got[S1K].urgent is False


READ = datetime(2026, 12, 22, 14, 15)


def _day(units, status="submitted", invoice_id=None, confirmed=None, asin=S1K):
    return {"status": status, "invoice_id": invoice_id, "shipment_confirmed_at": confirmed,
            "entries": [{"asin": asin, "units": units}]}


def test_have_counts_uninvoiced_days():
    days = [_day(10, "open"), _day(20, "submitted"), _day(30, "verified")]
    assert dp.have_units({S1K: 100}, days, READ) == {S1K: 160}


def test_have_counts_days_confirmed_after_the_stock_read():
    days = [_day(40, "shipped", 7, datetime(2026, 12, 22, 14, 30)),
            _day(50, "shipped", 8, datetime(2026, 12, 22, 13, 0)),
            _day(60, "shipped", 9, None)]
    assert dp.have_units({S1K: 100}, days, READ) == {S1K: 140}


def test_have_keeps_fba_only_asins():
    assert dp.have_units({S500: 5}, [_day(3)], READ) == {S500: 5, S1K: 3}


def test_have_skips_an_uninvoiced_day_already_confirmed_before_the_read():
    """Invoiced only after shipment creation (owner, 21 Dec): between the two, the boxes are in
    Amazon's inbound already, so counting the day as well would plan them twice."""
    days = [_day(70, "verified", None, datetime(2026, 12, 22, 12, 0)),
            _day(80, "verified", None, datetime(2026, 12, 22, 15, 0))]
    assert dp.have_units({S1K: 100}, days, READ) == {S1K: 180}
