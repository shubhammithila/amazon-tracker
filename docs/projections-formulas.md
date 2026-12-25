# Projections tab: how every figure is calculated

Updated 25 Dec 2026 (no markup; FBA from Amazon sales; safety days; higher of the 7-day and 30-day rates).
Code: `app/projections/logic.py` (`compute`). Sales come from the Profit tab.

## Inputs

| Input | Where it comes from | Where you change it |
|---|---|---|
| **kg 30d** | Weight ordered in the last 30 days (ending yesterday), **all channels**: Amazon + Flipkart + website. Units ordered × pack weight. | Not editable (live sales) |
| **kg 7d** | The same for the last 7 days | Not editable |
| **Amazon kg 30d / 7d** | Amazon units ordered × pack weight. Used **only** for Ideal FBA. | Not editable |
| **Growth** | The company growth you expect, applied to every product (25 Dec: **1.0** = +100%) | Settings bar |
| **Seasonal** | A multiplier for each product (1 = normal, 1.5 = festive) | Seasonal column, per product |
| **Lead times** | Supplier→WH, Packing, WH→IXD, IXD→FBA, in days | The four columns, per product |
| **Safety days** | Extra days of Amazon sales held at FBA. Default **7**, range 0–60 | Safety (d) column, per product |
| **Slips** | How late each leg can run, as a % of its own days (25 Dec: 40 / 30 / 40 / 30) | Settings bar |

## Formulas

| Figure | Formula |
|---|---|
| **Daily rate** | The **higher** of (kg 7d ÷ 7) and (kg 30d ÷ 30) |
| **Amazon daily rate** | The same on Amazon kg only |
| **Uplift** | Seasonal × (1 + growth) |
| **Projection 30d** | Daily rate × uplift × 30 |
| **Lead total** | Supplier→WH + Packing + WH→IXD + IXD→FBA |
| **WH buffer** (days) | Supplier→WH × slip₁% + Packing × slip₂% + WH→IXD × slip₃% + IXD→FBA × slip₄% |
| **Safety kg** | Amazon daily rate × uplift × safety days |
| **Ideal FBA** | Amazon daily rate × uplift × lead total + safety kg. **Amazon only** |
| **Total stock to hold** | Daily rate × uplift × (lead total + WH buffer) + safety kg. **All channels** |
| **Ideal WH** | Total stock to hold − Ideal FBA. Safety days don't change it. |
| **Cover days** | Lead total + WH buffer + safety days |
| **In FBA / transit** | Latest FBA Inventory API run: on hand + reserved + inbound, × pack weight |
| **To purchase** | Total stock to hold − In FBA / transit. Never below 0. Your own warehouse stock is not subtracted yet. |

Special cases:
- **No 7-day figure, or a quiet week**, means the 30-day rate. A busy week raises the rate at once.
- **Unknown pack weight** shows a dash, never 0 kg.
- **A product with no Amazon figure** counts all of its sales as Amazon's.
- **Removed on 25 Dec 2026:** the ×1.5 markup (Flipkart and website sales are now in the kg) and the 7-day weight setting (replaced by "the higher of").

## Worked example (growth 100%)

The product: 3,000 kg in 30 days overall and 840 kg in the last 7. Of that, Amazon sold 1,800 kg and 490 kg.
Seasonal is 1.0, lead times are 5 / 2 / 10 / 5, safety is 7 days, and 1,500 kg sits at FBA or is on its way.

| Step | Calculation | Result |
|---|---|---|
| Daily rate | higher of 840/7 = 120 and 3000/30 = 100 | **120 kg/day** |
| Amazon daily rate | higher of 490/7 = 70 and 1800/30 = 60 | **70 kg/day** |
| Uplift | 1.0 × (1 + 1.0) | 2 |
| Projection 30d | 120 × 2 × 30 | **7,200 kg** |
| Lead total | 5 + 2 + 10 + 5 | **22 days** |
| WH buffer | 5×40% + 2×30% + 10×40% + 5×30% | **8.1 days** |
| Safety kg | 70 × 2 × 7 | **980 kg** |
| Ideal FBA | 70 × 2 × 22 + 980 = 3,080 + 980 | **4,060 kg** |
| Total stock to hold | 120 × 2 × (22 + 8.1) + 980 = 7,224 + 980 | **8,204 kg** |
| Ideal WH | 8,204 − 4,060 | **4,144 kg** |
| To purchase | 8,204 − 1,500 | **6,704 kg** |

## What each lever does (same example)

| If you change… | Total to hold | Ideal FBA | Ideal WH |
|---|---|---|---|
| Nothing (as above) | 8,204 | 4,060 | 4,144 |
| Growth 100% → 50% | 6,153 | 3,045 | 3,108 |
| Seasonal 1.0 → 1.5 (festive) | 12,306 | 6,090 | 6,216 |
| Safety 7 → 14 days | 9,184 | 5,040 | 4,144 |
| Safety 7 → 0 days | 7,224 | 3,080 | 4,144 |
| WH→IXD 10 → 7 days | 7,196 | 3,640 | 3,556 |
| WH→IXD slip 40% → 50% | 8,444 | 4,060 | 4,384 |
| A quiet week (560 kg overall / 280 kg Amazon in 7 days) | 6,860 | 3,480 | 3,380 |
