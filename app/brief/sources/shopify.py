"""Morning brief: Shopify revenue per IST day and selling products that are out of stock. Read-only.

Token: the app's client-credentials grant (the same one `Mithila Shopify Reports` uses).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import httpx

from app import ist
from app.config import get_settings

API_VERSION = "2025-07"
MAX_PAGES = 20
QUERY = """
query($q: String!, $after: String) {
  orders(first: 100, query: $q, after: $after, sortKey: CREATED_AT) {
    edges { node {
      createdAt cancelledAt
      totalPriceSet { shopMoney { amount } }
      lineItems(first: 50) { edges { node { quantity product { id title totalInventory tracksInventory } } } }
    } }
    pageInfo { hasNextPage endCursor }
  }
}"""


async def shopify(*, client: httpx.AsyncClient, today: date) -> dict:
    s = get_settings()
    if not s.shopify_configured:
        raise RuntimeError("Shopify not configured")
    shop = s.shopify_shop.replace("https://", "").strip("/")
    tok = await client.post(f"https://{shop}/admin/oauth/access_token",
                            json={"client_id": s.shopify_client_id, "client_secret": s.shopify_client_secret,
                                  "grant_type": "client_credentials"})
    if tok.status_code != 200:
        raise RuntimeError(f"Shopify token failed: HTTP {tok.status_code}")
    head = {"X-Shopify-Access-Token": tok.json().get("access_token", ""), "Content-Type": "application/json"}

    since = today - timedelta(days=30)
    q = f"created_at:>={since.isoformat()}"
    days = {(today - timedelta(days=n)).isoformat(): 0.0 for n in range(8, 0, -1)}
    sold: dict[str, dict] = {}
    after = None
    for _ in range(MAX_PAGES):
        r = await client.post(f"https://{shop}/admin/api/{API_VERSION}/graphql.json", headers=head,
                              json={"query": QUERY, "variables": {"q": q, "after": after}})
        r.raise_for_status()
        conn = ((r.json().get("data") or {}).get("orders") or {})
        for e in conn.get("edges") or []:
            o = e["node"]
            if o.get("cancelledAt"):
                continue
            day = ist.to_ist(datetime.fromisoformat(o["createdAt"].replace("Z", "+00:00"))).date().isoformat()
            if day in days:
                days[day] += float(((o.get("totalPriceSet") or {}).get("shopMoney") or {}).get("amount") or 0)
            for li in (o.get("lineItems") or {}).get("edges") or []:
                n = li["node"]
                p = n.get("product") or {}
                if not p.get("id"):
                    continue
                rec = sold.setdefault(p["id"], {"title": p.get("title"), "units_30d": 0,
                                                "inv": p.get("totalInventory"), "tracks": p.get("tracksInventory")})
                rec["units_30d"] += int(n.get("quantity") or 0)
        info = conn.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            break
        after = info.get("endCursor")
    oos = [{"title": p["title"], "units_30d": p["units_30d"]} for p in sold.values()
           if p["tracks"] and p["inv"] is not None and int(p["inv"]) <= 0 and p["units_30d"] > 0]
    return {"days": [{"date": d, "revenue": round(v, 2)} for d, v in days.items()],
            "oos_with_sales": sorted(oos, key=lambda p: -p["units_30d"])}
