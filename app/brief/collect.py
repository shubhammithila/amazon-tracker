"""Morning brief collector: run every source in isolation and gather one dated snapshot.

A source that raises or times out becomes ``{"error": "<Type>: <message>"}`` in its section and the
others still run, so one throttled report never costs the whole brief. All sources are read-only.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from typing import Awaitable, Callable

import httpx

SOURCE_TIMEOUT = 900  # seconds; a report queued behind others has taken 10+ minutes
#: Per-area overrides. Ads reports sit ~15–17 minutes in Amazon's queue (measured 20 Nov 2026).
SOURCE_TIMEOUTS = {"ads": 2700}

Source = Callable[[], Awaitable[dict]]


def _error(exc: BaseException) -> str:
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg[:200]}" if msg else type(exc).__name__


async def _run(fn: Source, timeout: float) -> dict:
    try:
        return await asyncio.wait_for(fn(), timeout)
    except asyncio.TimeoutError:
        return {"error": f"TimeoutError: no answer within {timeout:g} s"}
    except Exception as exc:  # noqa: BLE001 - isolation is the point
        return {"error": _error(exc)}


def live_sources(today: date, *, spapi_client: httpx.AsyncClient, http: httpx.AsyncClient,
                 only: set[str] | None = None) -> dict[str, Source]:
    """The real, read-only sources. The 30-day orders report is downloaded once and shared."""
    from app.brief.sources import ads as ads_src
    from app.brief.sources import amazon
    from app.brief.sources import shiprocket as sr
    from app.brief.sources import shopify as sh

    lock = asyncio.Lock()
    cache: dict = {}

    async def rows():
        async with lock:
            if "rows" not in cache:
                try:
                    cache["rows"] = await amazon.orders_rows(client=spapi_client, today=today)
                except Exception as exc:  # noqa: BLE001 - remembered so 3 sources don't re-request it
                    cache["exc"] = exc
                    cache["rows"] = None
        if cache["rows"] is None:
            raise cache["exc"]
        return cache["rows"]

    c = spapi_client
    all_sources: dict[str, Source] = {
        "sales": lambda: amazon.sales(client=c, today=today),
        "asins": lambda: _with(rows, lambda r: amazon.asins(client=c, today=today, rows=r)),
        "stock": lambda: _with(rows, lambda r: amazon.stock(client=c, today=today, rows=r)),
        "inbound": lambda: amazon.inbound(client=c, today=today),
        "easy_ship": lambda: amazon.easy_ship(client=c, today=today),
        "ads": lambda: ads_src.ads(today=today),
        "returns": lambda: _with(rows, lambda r: amazon.returns(client=c, today=today, rows=r)),
        "feedback": lambda: amazon.feedback(client=c, today=today),
        "health": lambda: amazon.health(client=c, today=today),
        "listings": lambda: amazon.listings(client=c, today=today),
        "shiprocket": lambda: sr.shiprocket(client=http, now_utc=datetime.now(timezone.utc)),
        "shopify": lambda: sh.shopify(client=http, today=today),
    }
    return {k: v for k, v in all_sources.items() if not only or k in only}


async def _with(rows, fn):
    return await fn(await rows())


async def collect(today: date, *, sources: dict[str, Source] | None = None,
                  only: set[str] | None = None) -> dict:
    if sources is not None:
        return await _gather(today, sources)
    from app.config import get_settings

    timeout = get_settings().sp_api_timeout
    async with httpx.AsyncClient(timeout=timeout) as spapi_client, httpx.AsyncClient(timeout=60) as http:
        return await _gather(today, live_sources(today, spapi_client=spapi_client, http=http, only=only))


async def _gather(today: date, sources: dict[str, Source]) -> dict:
    names = list(sources)
    results = await asyncio.gather(*(_run(sources[n], SOURCE_TIMEOUTS.get(n, SOURCE_TIMEOUT)) for n in names))
    return {"date": today.isoformat(), "sections": dict(zip(names, results))}
