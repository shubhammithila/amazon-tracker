# Portfolio: Flipkart + website sales and profit (24 Dec 2026)

## What the owner asked for
"I want to integrate fk and website sales as well in the portfolio app … bifurcation bhi dikhe jab dekhna
chahe and total dikhe by default." He approved the mockup (channel switch All / Amazon / Flipkart / Website,
"Show split" sub-rows, a mix bar, KPI split bar) and decided:
- the Scale/Kill verdicts use OVERALL sales (all channels);
- profit per channel (not sales only);
- channel SKU mapping comes from the Shipments tool (Catalog → Channels) when we cannot build it ourselves.

## Approach (chosen)
**The Mac pushes, the server merges.** The Mac already pulls Flipkart (Seller API), Shopify and Shiprocket
every morning for the briefs, and `website_brief` already works out per-order freight, RTO freight, COD and
gateway fees. A daily Mac job (`channel_sync/channel_sync.py`) turns those into per-day, per-ASIN rows and
POSTs them to the app (`POST /portfolio/channels/import`, header token `CHANNEL_IMPORT_TOKEN`). No third-party
keys go on the EC2 box.

Rejected: (a) the server pulls Flipkart/Shopify/Shiprocket itself. That needs four new secrets on the box and
a second copy of the website cost engine, and Shiprocket locks the account on repeated logins. (b) A separate
"All channels" tab. That gives two places to read a product's sales.

## Data
`channel_sales_daily` (day, channel ∈ {flipkart, website}, asin, units_ordered, units_refunded, sales,
refunded, fees, net, synced_at). Primary key (day, channel, asin). An import replaces every (channel, day) it
carries, so a re-run is idempotent.
- **Money is ex-GST**, like Amazon's: gross / (1 + rate). The rate comes from the HSN master, 5% by default.
- **Flipkart:** sales = selling price ex-GST of non-cancelled items. Fees = price − settlement, where the
  settlement rate per SKU comes from the Flipkart price job's settlement calculator (median rate as the
  fallback). Returns count as refunded. Net = sales − refunded − fees. Labelled "estimated".
- **Website:** sales = order value ex-GST of shipped orders (cancelled and not-shipped excluded). Fees =
  forward freight + RTO freight + COD fee + gateway fee, split to lines by line value. RTO orders count as
  refunded. Net = sales − refunded − fees. Meta/Google ad cost is NOT deducted (v1); the screen says so.

## Merge (server, `app/portfolio/channels.py`)
- Each size row keeps its Amazon figures in `by_channel.amazon`. Flipkart and website figures for its ASIN
  are added to the top-level sales, refunded, fees_total, net, units and weight fields, with the ratios
  recomputed.
- Catalogue ASINs that sold only off Amazon get a row too.
- `_sum_sizes` sums `by_channel`, so parents, totals and verdicts are all-channel.
- TACOS = Amazon ad spend / total sales.

## Screen
- Channel switch (All default / Amazon / Flipkart / Website). It swaps the displayed figures for
  `by_channel[ch]`.
- "Show split" adds three sub-rows per product.
- A mix bar column and a KPI split bar.
- Flipkart/website ad spend and TACOS show "—".
- A coverage note shows the last import per channel.

## Left to the builder
Exact CSS. The mix bar uses three fixed channel colours with a legend.
