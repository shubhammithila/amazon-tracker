# Ideal FBA cushion: safety days + follow growth fast (25 Dec 2026)

Status: draft for Shubham's approval.

## Why
After the ×1.5 markup was removed and FBA switched to Amazon-only sales, Ideal FBA "feels too less". It plans for an
average day with no cushion: daily sales swing ±30–80% (Usna ±40%, Makai ±80%), and on 21 Dec five ASINs lost the
Buy Box only because FBA ran dry. Goal: never lose the Buy Box to an FBA stock-out.

## Approaches (Shubham picked A + C)
| | Idea | Verdict |
|---|---|---|
| A | Safety days at FBA on top of the lead time | **Picked** |
| B | Safety from the sales swing (1.65 × SD × √lead) | Not picked: harder to check by hand |
| C | Daily rate = the higher of the 7-day and 30-day rates | **Picked** |
| D | An FBA-only markup | Not picked: the blunt tool just removed |

## The rules
1. **Daily rate (C)** = max(kg 7d ÷ 7, kg 30d ÷ 30). No 7-day figure means the 30-day rate alone. This applies to both
   the all-channel rate and the Amazon rate. The **7-day weight** setting is removed from the settings bar (unused).
2. **Safety days (A)**: a new editable column for each product, whole days from 0 to 60, **default 7**.
3. **Ideal FBA** = Amazon daily rate × uplift × (lead total + safety days).
4. **Total stock to hold** = all-channel daily × uplift × (lead total + WH buffer) + Amazon daily × uplift × safety days.
   The safety stock is extra stock bought for FBA, so the total grows by the same kg.
5. **Ideal WH** = total − Ideal FBA. It is unchanged by the safety days.
6. **Cover days** = lead total + WH buffer + safety days.
7. Unchanged: uplift (seasonal × (1 + growth)), lead times, slips, To purchase, Amazon-only FBA.

## Effect on live data (25 Dec, growth 100%)
Ideal FBA total goes from 19,013 to 26,192 kg (+38%), and total to hold from 33,709 to 42,416 kg (+26%).
Examples: Chana Sattu 1,957 → 2,662 kg; Usna 1,424 → 2,060; Makai 590 → 930.
Growth is set to 100% today. With the cushion in place, Shubham may want to lower it; that is his call, not part of this change.

## Constraints
- The FBA packing planner reads Ideal FBA, so it picks this up with no change. When the planner branch is merged,
  `safety_days` must sit under the 9 am–7 pm edit lock like the other Projections inputs.
- New nullable column `projection_row.safety_days` (Alembic); empty means the default of 7.
- Update `docs/projections-formulas.md` with the new formulas and example.

## Left to the builder
The column's place on screen (in the lead-times group, after IXD→FBA) and the tooltip wording.
