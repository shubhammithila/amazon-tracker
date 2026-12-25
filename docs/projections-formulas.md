# Projections tab: how every figure is calculated

Updated 25 Dec 2026. The code is `app/projections/logic.py` (`compute`); sales come from the Profit tab.

## Inputs

| Input | Where it comes from | Where you change it |
|---|---|---|
| **kg 30d** | Weight ordered in the last 30 days (ending yesterday), **all channels**: Amazon + Flipkart + website. Units ordered × pack weight. | Not editable (live sales) |
| **kg 7d** | The same for the last 7 days | Not editable |
| **Amazon kg 30d / 7d** | Amazon units ordered × pack weight. Used **only** for Ideal FBA. | Not editable |
| **7-day weight** | Share of the daily rate taken from the last 7 days; the rest comes from the last 30. Live: **0.4** | Settings bar |
| **Growth** | The company growth you expect, applied to every product. Live: **0.5** (+50%) | Settings bar |
| **Seasonal** | A multiplier for each product (1 = normal, 1.5 = festive) | Seasonal column, per product |
| **Lead times** | Supplier→WH, Packing, WH→IXD, IXD→FBA, in days | The four columns, per product |
| **Slips** | How late each leg can run, as a % of its own days. Live: 40 / 30 / 40 / 30 | Settings bar |

## Formulas

| Figure | Formula |
|---|---|
| **Daily rate** | 7-day weight × (kg 7d ÷ 7) + (1 − 7-day weight) × (kg 30d ÷ 30) |
| **Amazon daily rate** | The same formula on Amazon kg only |
| **Uplift** | Seasonal × (1 + growth) |
| **Projection 30d** | Daily rate × uplift × 30 |
| **Lead total** | Supplier→WH + Packing + WH→IXD + IXD→FBA |
| **WH buffer** (days) | Supplier→WH × slip₁% + Packing × slip₂% + WH→IXD × slip₃% + IXD→FBA × slip₄% |
| **Total stock to hold** | Daily rate × uplift × (lead total + WH buffer). **All channels** |
| **Ideal FBA** | Amazon daily rate × uplift × lead total. **Amazon only** |
| **Ideal WH** | Total stock to hold − Ideal FBA. The warehouse holds the Flipkart and website share plus the buffer. |
| **Cover days** | Lead total + WH buffer |
| **In FBA / transit** | Latest FBA Inventory API run: on hand + reserved + inbound, × pack weight |
| **To purchase** | Total stock to hold − In FBA / transit. Never below 0. Your own warehouse stock is not subtracted yet. |

Special cases:
- **No 7-day figure** means the 30-day rate is used on its own. A 7-day figure of 0 kg is a real quiet week and is blended in.
- **Unknown pack weight** shows a dash, never 0 kg.
- **A product with no Amazon figure** counts all of its sales as Amazon's.
- **No markup since 25 Dec 2026.** The old ×1.5 stood in for Flipkart and website sales, which are now in the kg figures.

## Worked example (live settings)

The product: 3,000 kg in 30 days overall, 840 kg in the last 7. Of that, Amazon sold 1,800 kg and 490 kg.
Seasonal is 1.0, lead times are 5 / 2 / 10 / 5, and 1,500 kg sits at FBA or is on its way.

| Step | Calculation | Result |
|---|---|---|
| Daily rate | 0.4 × 840/7 + 0.6 × 3000/30 = 0.4 × 120 + 0.6 × 100 | **108 kg/day** |
| Amazon daily rate | 0.4 × 490/7 + 0.6 × 1800/30 = 0.4 × 70 + 0.6 × 60 | **64 kg/day** |
| Uplift | 1.0 × (1 + 0.5) | 1.5 |
| Projection 30d | 108 × 1.5 × 30 | **4,860 kg** |
| Lead total | 5 + 2 + 10 + 5 | **22 days** |
| WH buffer | 5×40% + 2×30% + 10×40% + 5×30% = 2 + 0.6 + 4 + 1.5 | **8.1 days** |
| Total stock to hold | 108 × 1.5 × (22 + 8.1) = 162 × 30.1 | **4,876 kg** |
| Ideal FBA | 64 × 1.5 × 22 = 96 × 22 | **2,112 kg** |
| Ideal WH | 4,876 − 2,112 | **2,764 kg** |
| To purchase | 4,876 − 1,500 | **3,376 kg** |

## What each lever does (same example)

| If you change… | Result |
|---|---|
| Growth 0.5 → 0.3 | Uplift becomes 1.3: total is 4,226 kg, FBA 1,830 kg |
| Seasonal 1.0 → 1.5 (festive) | Uplift becomes 2.25: total is 7,314 kg, FBA 3,168 kg |
| 7-day weight 0.4 → 0.6 | Daily rate is 112 kg (0.6 × 120 + 0.4 × 100), which leans more on the recent week |
| WH→IXD 10 → 7 days | Lead total is 19 and buffer 6.9, so total is 4,196 kg and FBA 1,824 kg |
| WH→IXD slip 40% → 50% | Buffer is 9.1 days, so total is 5,038 kg; FBA is unchanged |
| More website sales (+300 kg/30d, none on Amazon) | Total goes up and Ideal WH goes up; Ideal FBA is unchanged |
