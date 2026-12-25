"""The channel switch, mix bar and split rows on the Portfolio screen (owner 24 Dec 2026)."""
from tests.js_harness import run_portfolio_js

ROW = """const row = {product: "Chana Sattu", sales: 1800, net: 890, units: 7, units_ordered: 8, ad_spend: 100,
  weight: 1, weight_kg: 7, by_channel: {
    amazon:   {sales: 1000, net: 400, units: 4, units_ordered: 4, units_refunded: 0, refunded: 0, fees_total: 500, ad_spend: 100, net_pct: 0.4, tacos: 0.1},
    flipkart: {sales: 500,  net: 350, units: 2, units_ordered: 2, units_refunded: 0, refunded: 0, fees_total: 150, ad_spend: null, net_pct: 0.7, tacos: null},
    website:  {sales: 300,  net: 140, units: 1, units_ordered: 2, units_refunded: 1, refunded: 100, fees_total: 60, ad_spend: null, net_pct: 0.47, tacos: null}}};"""


def test_projecting_a_row_onto_flipkart_reads_flipkart_only():
    got = run_portfolio_js(ROW + """
      const fk = project(row, "flipkart");
      emit({sales: fk.sales, net: fk.net, ad: fk.ad_spend, kg: fk.weight_kg, acos: fk.acos,
            all: project(row, "all").sales});""")
    assert got == {"sales": 500, "net": 350, "ad": None, "kg": 2, "acos": None, "all": 1800}


def test_the_mix_bar_shows_in_the_all_view_only():
    got = run_portfolio_js(ROW + """
      const a = mixBar(row); channel = "amazon"; const b = mixBar(row);
      emit({all: a.includes("mx-flipkart") && a.includes("mx-website"), amazon: b});""")
    assert got == {"all": True, "amazon": ""}


def test_show_split_adds_one_row_per_channel():
    got = run_portfolio_js(ROW + """
      const off = splitRows(row); showSplit = true; const on = splitRows(row);
      emit({off, rows: (on.match(/class="chrow"/g) || []).length, fk: on.includes("Flipkart")});""")
    assert got == {"off": "", "rows": 3, "fk": True}


def test_ad_spend_is_a_dash_off_amazon():
    got = run_portfolio_js(ROW + """emit(COLUMN_DEFS.ad_spend.row(project(row, "website")));""")
    assert "—" in got


def test_website_shows_its_meta_spend_and_the_kpi_label_names_the_source():
    got = run_portfolio_js(ROW.replace("refunded: 100, fees_total: 60, ad_spend: null", "refunded: 100, fees_total: 60, ad_spend: 80") + """
      emit({cell: COLUMN_DEFS.ad_spend.row(project(row, "website")),
            all: adSpendLabel("all"), web: adSpendLabel("website"), fk: adSpendLabel("flipkart"), amz: adSpendLabel("amazon")});""")
    assert "—" not in got["cell"] and "80" in got["cell"]
    assert got["all"] == "Ad spend (Amazon + Meta)"
    assert got["web"] == "Ad spend (Meta)"
    assert got["fk"] == "Ad spend (not imported)"
    assert got["amz"] == "Ad spend (Amazon)"
