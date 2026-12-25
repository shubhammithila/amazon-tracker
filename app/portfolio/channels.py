"""Flipkart and website figures, merged into the Portfolio rows (owner, 24 Dec 2026).

"I want to integrate fk and website sales as well in the portfolio app … bifurcation bhi dikhe jab dekhna
chahe and total dikhe by default." Verdicts use OVERALL sales; profit is shown per channel.

The numbers arrive per day and ASIN from the server sync job (`deploy/channel-sync`, `POST /portfolio/channels/import`), already ex-GST, as
sales, refunded, fees (every channel deduction before COGS and ads) and net = sales - refunded - fees. Here
they are only ADDED: each size row keeps its Amazon figures under ``by_channel["amazon"]`` and its top-level
money and units become the all-channel sums, with every ratio recomputed from those sums (`_sum_sizes`'
rule). Parents, totals and verdicts are built from the size rows, so they are all-channel without a second
code path.

Ad spend: Amazon's from its economics feed; the website's is Meta spend allocated per ASIN by the server
sync (owner 25 Dec: "website me meta and google spend bhi daal hi do"); Flipkart's stays ``None`` (no ads
API: unknown, not zero). A size's ``ad_spend`` is every KNOWN channel's spend and TACOS is that over ALL
sales. An imported ``net`` is already after its own ad spend, as Amazon's netProceeds is.
"""
from __future__ import annotations

from typing import Mapping, Sequence

CHANNELS = ("amazon", "flipkart", "website")
OTHER = ("flipkart", "website")
LABELS = {"amazon": "Amazon", "flipkart": "Flipkart", "website": "Website"}
#: The fee-row name each channel's deductions are filed under in a size's `fees` breakdown.
FEE_NAMES = {"flipkart": "Flipkart fees (estimated)", "website": "Website shipping and payment"}

_MONEY = ("sales", "refunded", "fees_total", "net")
_UNITS = ("units", "units_ordered", "units_refunded")


def ex_gst(gross: float, rate_pct: float) -> float:
    """A GST-inclusive amount without its GST, to the paisa."""
    return round(float(gross) / (1 + float(rate_pct) / 100.0), 2)


def _ratio(part, whole):
    return part / whole if whole else None


def part(*, sales=0.0, refunded=0.0, fees_total=0.0, net=0.0, units=0, units_ordered=0,
         units_refunded=0, ad_spend=None) -> dict:
    """One channel's figures for one row, with its ratios. `ad_spend` None means "not known"."""
    sales, refunded, fees_total, net = (round(float(x or 0), 2) for x in (sales, refunded, fees_total, net))
    return {
        "sales": sales, "refunded": refunded, "fees_total": fees_total, "net": net,
        "units": int(units or 0), "units_ordered": int(units_ordered or 0),
        "units_refunded": int(units_refunded or 0),
        "ad_spend": None if ad_spend is None else round(float(ad_spend), 2),
        "net_pct": _ratio(net, sales), "refunds_pct": _ratio(refunded, sales),
        "fees_pct": _ratio(fees_total, sales),
        "tacos": None if ad_spend is None else _ratio(float(ad_spend), sales),
        "returns_pct": _ratio(int(units_refunded or 0), int(units_ordered or 0)),
    }


def from_import(row: Mapping) -> dict:
    """An imported channel row (sales, refunded, fees, net, units_ordered, units_refunded) as a `part`."""
    ordered = int(row.get("units_ordered") or 0)
    refunded_units = int(row.get("units_refunded") or 0)
    return part(sales=row.get("sales"), refunded=row.get("refunded"), fees_total=row.get("fees"),
                net=row.get("net"), units=ordered - refunded_units, units_ordered=ordered,
                units_refunded=refunded_units, ad_spend=row.get("ad_spend"))


def merge_into_size(size: dict, others: Mapping[str, Mapping | None]) -> None:
    """Add the other channels' figures to one size row, in place. See the module docstring."""
    by = {"amazon": part(**{k: size.get(k) for k in _MONEY + _UNITS}, ad_spend=size.get("ad_spend") or 0.0)}
    for ch in OTHER:
        row = (others or {}).get(ch)
        if row:
            by[ch] = from_import(row)
    size["by_channel"] = by
    extra = [by[ch] for ch in OTHER if ch in by]
    if not extra:
        return
    for key in _MONEY:
        size[key] = round(by["amazon"][key] + sum(p[key] for p in extra), 2)
    for key in _UNITS:
        size[key] = by["amazon"][key] + sum(p[key] for p in extra)
    size["ad_spend"] = round(by["amazon"]["ad_spend"] + sum(p["ad_spend"] or 0 for p in extra), 2)
    fees = dict(size.get("fees") or {})
    for ch in OTHER:
        if ch in by and by[ch]["fees_total"]:
            fees[FEE_NAMES[ch]] = by[ch]["fees_total"]
    size["fees"] = fees

    from app.shipment.logic import line_weight

    weight = float(size.get("weight") or 0)
    if weight > 0:
        size["weight_kg"] = line_weight(size["units"], weight)
        size["weight_ordered_kg"] = line_weight(size["units_ordered"], weight)
        size["net_weighed"] = size["net"]
        size["net_per_kg"] = round(size["net"] / size["weight_kg"], 2) if size["weight_kg"] else None
    elif size["units"] > 0:
        size["weight_unknown"] = 1
    sales = size["sales"]
    size["net_pct"] = _ratio(size["net"], sales)
    size["refunds_pct"] = _ratio(size["refunded"], sales)
    size["fees_pct"] = _ratio(size["fees_total"], sales)
    size["tacos"] = _ratio(float(size.get("ad_spend") or 0), sales)
    size["returns_pct"] = _ratio(size["units_refunded"], size["units_ordered"])


def sum_by_channel(rows: Sequence[Mapping]) -> dict:
    """`by_channel` of many rows added up per channel, ratios recomputed from the sums."""
    out: dict[str, dict] = {}
    for ch in CHANNELS:
        parts = [r["by_channel"][ch] for r in rows if ch in (r.get("by_channel") or {})]
        if not parts:
            continue
        spends = [p["ad_spend"] for p in parts if p["ad_spend"] is not None]
        out[ch] = part(**{k: sum(p[k] for p in parts) for k in _MONEY + _UNITS},
                       ad_spend=sum(spends) if spends else None)
    return out


def other_only_econ(asin: str, catalogue_entry: Mapping | None) -> dict:
    """An empty Amazon economics row for an ASIN that sold only on Flipkart or the website."""
    parent = (catalogue_entry or {}).get("parent_asin") or asin
    return {"childAsin": asin, "parentAsin": parent, "sales": {}, "netProceeds": {"total": 0}, "ads": []}
