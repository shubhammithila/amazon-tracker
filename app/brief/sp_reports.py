"""Create, poll and download any SP-API report. Read-only: creating a report changes nothing at Amazon.

The same flow as `app.repeat.fetch.fetch_rows`, generalised to any report type and to JSON documents,
and reusing its quota patience (`_patient`) and poll pacing so the two cannot drift apart.
"""
from __future__ import annotations

import asyncio
import csv
import gzip
import io
import json
from datetime import date, timedelta
from typing import Literal

from app import ist
from app.config import get_settings
from app.repeat.fetch import POLL_INTERVAL, POLL_MAX, REPORTS, ReportFailed, _patient
from app.shipment import spapi

__all__ = ["fetch_report", "ReportFailed"]


async def fetch_report(report_type: str, start: date | None, end: date | None, *, client,
                       options: dict | None = None, fmt: Literal["tsv", "json"] = "tsv",
                       sleep=asyncio.sleep) -> list[dict] | dict:
    """Rows (TSV) or the parsed document (JSON) for IST days start..end inclusive.

    ``start``/``end`` of None leaves the dates out, for reports that take none (seller performance,
    suppressed listings)."""
    body: dict = {"reportType": report_type, "marketplaceIds": [get_settings().sp_api_marketplace_id]}
    if start is not None:
        body["dataStartTime"] = ist.utc_instant(start)
    if end is not None:
        body["dataEndTime"] = ist.utc_instant(end + timedelta(days=1))
    if options:
        body["reportOptions"] = options
    created = await _patient(lambda: spapi._post(f"{REPORTS}/reports", body, client=client), sleep)
    report_id = created["reportId"]
    for _ in range(POLL_MAX):
        status = await _patient(lambda: spapi._get(f"{REPORTS}/reports/{report_id}", client=client), sleep)
        state = status.get("processingStatus")
        if state == "DONE":
            return await _download(status["reportDocumentId"], client, fmt)
        if state in ("FATAL", "CANCELLED"):
            raise ReportFailed(f"Amazon reported {state} for {report_type}")
        await sleep(POLL_INTERVAL)
    raise ReportFailed(f"{report_type} still not ready after {POLL_MAX} polls")


async def _download(document_id: str, client, fmt: str):
    doc = await spapi._get(f"{REPORTS}/documents/{document_id}", client=client)
    raw = (await client.get(doc["url"])).content
    if doc.get("compressionAlgorithm") == "GZIP":
        raw = gzip.decompress(raw)
    text = raw.decode("utf-8", "replace")
    if fmt == "json":
        return json.loads(text) if text.strip() else {}
    return list(csv.DictReader(io.StringIO(text), delimiter="\t"))
