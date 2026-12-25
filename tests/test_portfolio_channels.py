"""Flipkart + website figures merged into the Portfolio rows (owner, 24 Dec 2026)."""
from app.portfolio import channels, logic


def _econ(asin, sales, net, units, parent="P1"):
    return {
        "childAsin": asin, "parentAsin": parent,
        "sales": {"orderedProductSales": sales, "netProductSales": sales, "netUnitsSold": units,
                  "unitsOrdered": units, "unitsRefunded": 0},
        "netProceeds": {"total": net},
        "ads": [{"charge": {"totalAmount": 100}, "adTypeName": "SP"}],
    }


CAT = {"A1": {"name": "Chana Sattu 1kg", "brand": "Mithila", "weight": 1.0, "active": True},
       "A2": {"name": "Chana Sattu 500g", "brand": "Mithila", "weight": 0.5, "active": True}}

FK = {"A1": {"sales": 500.0, "refunded": 0.0, "fees": 150.0, "net": 350.0,
             "units_ordered": 2, "units_refunded": 0}}
WEB = {"A1": {"sales": 300.0, "refunded": 100.0, "fees": 60.0, "net": 140.0,
              "units_ordered": 2, "units_refunded": 1}}


def test_size_row_totals_are_all_channels_and_amazon_is_kept_apart():
    out = logic.portfolio([_econ("A1", 1000, 400, 4)], CAT, {}, other_channels={"flipkart": FK, "website": WEB})
    size = out["parents"][0]["sizes"][0]
    assert size["sales"] == 1800.0
    assert size["net"] == 890.0
    assert size["units"] == 4 + 2 + 1          # net units: website refunded one
    assert size["units_ordered"] == 8
    assert size["ad_spend"] == 100.0           # Amazon ads only
    assert round(size["tacos"], 4) == round(100 / 1800, 4)
    assert size["by_channel"]["amazon"]["sales"] == 1000.0
    assert size["by_channel"]["flipkart"]["net"] == 350.0
    assert size["by_channel"]["website"]["refunded"] == 100.0
    assert size["by_channel"]["flipkart"]["ad_spend"] is None
    assert size["weight_kg"] == 7.0


def test_parent_and_totals_sum_by_channel():
    out = logic.portfolio([_econ("A1", 1000, 400, 4), _econ("A2", 200, 50, 2)], CAT, {},
                          other_channels={"flipkart": FK, "website": WEB})
    parent = out["parents"][0]
    assert parent["sales"] == 2000.0
    assert parent["by_channel"]["amazon"]["sales"] == 1200.0
    assert parent["by_channel"]["flipkart"]["sales"] == 500.0
    assert out["totals"]["by_channel"]["website"]["net"] == 140.0
    assert round(parent["by_channel"]["amazon"]["net_pct"], 4) == round(450 / 1200, 4)


def test_asin_selling_only_off_amazon_still_gets_a_row():
    out = logic.portfolio([_econ("A2", 200, 50, 2)], CAT, {}, other_channels={"flipkart": FK})
    sizes = {s["asin"]: s for p in out["parents"] for s in p["sizes"]}
    assert sizes["A1"]["sales"] == 500.0
    assert sizes["A1"]["by_channel"]["amazon"]["sales"] == 0.0


def test_verdict_reads_overall_sales():
    # Amazon alone: 2 units -> DEAD (too little to judge). With Flipkart's units it is judged.
    econ = [_econ("A1", 200, 60, 2)]
    alone = logic.portfolio(econ, CAT, {})
    merged = logic.portfolio(econ, CAT, {}, other_channels={"flipkart": {
        "A1": {"sales": 3000.0, "refunded": 0.0, "fees": 900.0, "net": 2100.0, "units_ordered": 12, "units_refunded": 0}}})
    assert alone["parents"][0]["verdict"] == logic.VERDICT_DEAD
    assert merged["parents"][0]["verdict"] != logic.VERDICT_DEAD


def test_no_other_channels_leaves_rows_as_before_plus_amazon_split():
    out = logic.portfolio([_econ("A1", 1000, 400, 4)], CAT, {})
    size = out["parents"][0]["sizes"][0]
    assert size["sales"] == 1000.0
    assert set(size["by_channel"]) == {"amazon"}


def test_ex_gst_helper():
    assert channels.ex_gst(105.0, 5) == 100.0
    assert channels.ex_gst(118.0, 18) == 100.0


# ── Website ad spend (Meta), owner 25 Dec 2026: "website me meta and google spend bhi daal hi do" ──
WEB_ADS = {"A1": {"sales": 300.0, "refunded": 0.0, "fees": 60.0, "net": 160.0, "ad_spend": 80.0,
                  "units_ordered": 2, "units_refunded": 0}}


def test_website_ad_spend_joins_the_row_and_tacos_reads_all_ads_over_all_sales():
    out = logic.portfolio([_econ("A1", 1000, 400, 4)], CAT, {}, other_channels={"flipkart": FK, "website": WEB_ADS})
    size = out["parents"][0]["sizes"][0]
    assert size["by_channel"]["website"]["ad_spend"] == 80.0
    assert round(size["by_channel"]["website"]["tacos"], 4) == round(80 / 300, 4)
    assert size["by_channel"]["flipkart"]["ad_spend"] is None      # Flipkart ads stay unknown
    assert size["ad_spend"] == 180.0                               # Amazon 100 + website 80
    assert round(size["tacos"], 4) == round(180 / 1800, 4)
    assert size["net"] == 400.0 + 350.0 + 160.0                    # imported net already after Meta


def test_parent_and_totals_carry_website_ad_spend():
    out = logic.portfolio([_econ("A1", 1000, 400, 4)], CAT, {}, other_channels={"website": WEB_ADS})
    assert out["parents"][0]["ad_spend"] == 180.0
    assert out["totals"]["by_channel"]["website"]["ad_spend"] == 80.0
    assert out["totals"]["ad_spend"] == 180.0
