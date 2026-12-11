"""A bid that moved at Amazon is re-computed on its LIVE value, not skipped (11 Dec 2026).

Asked for as *"I should be able to apply to any bid any target whenever I want"*: rows whose bid was
changed outside the app since the data was fetched (Seller Central, the SBV2 bid script, the Amazon
team) used to be dropped as "moved". Now the rule's own arithmetic is redone on the live bid, every
guard runs again on the new number, and the ledger records the live bid as "before" so undo restores
what Amazon really held. The once-a-day-per-rule block is unchanged: the owner chose to keep it.
"""
from pathlib import Path

import pytest

from app.ads import logic, spapi_ads

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "templates" / "ads.html").read_text(encoding="utf-8")
LIMITS = {"min_bid": 1.0, "max_bid": 60.0}


def _change(old=10.0, new=9.0):
    return {"entity_id": "111", "writer": logic.WRITER_KEYWORD, "ad_product": "sp", "text": "kw",
            "old_bid": old, "new_bid": new, "match_type": "EXACT", "campaign_id": "c1",
            "ad_group_id": "g1"}


# ─── The pure function ───────────────────────────────────────────────────────


def test_a_percentage_is_taken_of_the_live_bid():
    row, reason = logic.rebase_on_live(_change(), 15.0, action=logic.ACTION_DECREASE_PCT, amount=10,
                                       guardrails=LIMITS)
    assert reason is None
    assert row["old_bid"] == 15.0 and row["new_bid"] == 13.5
    assert row["planned_old_bid"] == 10.0 and row["planned_new_bid"] == 9.0


def test_a_rupee_step_is_taken_from_the_live_bid():
    row, _ = logic.rebase_on_live(_change(new=12.0), 15.0, action=logic.ACTION_INCREASE_ABS,
                                  amount=2, guardrails=LIMITS)
    assert row["new_bid"] == 17.0


def test_a_set_bid_keeps_its_value_and_records_the_live_bid_as_before():
    row, _ = logic.rebase_on_live(_change(new=12.0), 15.0, action=logic.ACTION_SET, amount=12,
                                  guardrails=LIMITS)
    assert row["old_bid"] == 15.0 and row["new_bid"] == 12.0


def test_the_ceiling_and_floor_are_checked_again_on_the_new_number():
    _, reason = logic.rebase_on_live(_change(), 55.0, action=logic.ACTION_INCREASE_PCT, amount=20,
                                     guardrails=LIMITS)
    assert reason and "ceiling" in reason
    _, reason = logic.rebase_on_live(_change(), 1.05, action=logic.ACTION_DECREASE_PCT, amount=10,
                                     guardrails=LIMITS)
    assert reason and "minimum" in reason


def test_a_live_bid_already_at_the_target_is_not_sent():
    _, reason = logic.rebase_on_live(_change(new=12.0), 12.0, action=logic.ACTION_SET, amount=12,
                                     guardrails=LIMITS)
    assert reason and "already" in reason


def test_without_a_known_action_the_row_is_still_skipped_as_moved():
    """An old screen, or a hand-built request, sends no action: there is no arithmetic to redo."""
    row, reason = logic.rebase_on_live(_change(), 15.0, action="", amount=None, guardrails=LIMITS)
    assert row is None and "changed it since" in reason


# ─── The route ───────────────────────────────────────────────────────────────


@pytest.fixture
def amazon(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ads_endpoint", "https://ads.test", raising=False)
    sent = []
    live_bid = {"value": 15.0}

    async def live(_client, changes):
        return {str(c["entity_id"]): {"bid": live_bid["value"], "state": "ENABLED"} for c in changes}

    async def push(_client, rows, *, writer):
        sent.extend(rows)
        return [{"entity_id": r["entity_id"], "ok": True} for r in rows]

    monkeypatch.setattr(spapi_ads, "fetch_current_bids", live)
    monkeypatch.setattr(spapi_ads, "apply_changes", push)
    return sent


async def test_apply_redoes_the_rule_on_a_bid_that_moved(auth_client, amazon):
    body = (await auth_client.post("/ads/apply", json={
        "rule": "Spend > 100 -> bid decrease 10%", "action": logic.ACTION_DECREASE_PCT,
        "amount": 10, "changes": [_change()]})).json()
    assert body["applied"] == 1 and body["moved"] == [], body
    assert len(body["rebased"]) == 1 and body["rebased"][0]["new_bid"] == 13.5
    assert amazon[0]["new_bid"] == 13.5 and amazon[0]["old_bid"] == 15.0


async def test_apply_records_the_live_bid_so_undo_restores_it(auth_client, db, amazon):
    from sqlalchemy import select
    from app.models import AdsMutation
    await auth_client.post("/ads/apply", json={
        "rule": "Spend > 100 -> bid decrease 10%", "action": logic.ACTION_DECREASE_PCT,
        "amount": 10, "changes": [_change()]})
    row = (await db.execute(select(AdsMutation))).scalars().one()
    assert float(row.old_bid) == 15.0 and float(row.new_bid) == 13.5


async def test_apply_without_an_action_still_reports_moved(auth_client, amazon):
    body = (await auth_client.post("/ads/apply", json={
        "rule": "Spend > 100 -> bid decrease 10%", "changes": [_change()]})).json()
    assert body.get("applied", 0) == 0 and len(body["moved"]) == 1, body
    assert amazon == []


async def test_a_row_that_did_not_move_is_sent_exactly_as_previewed(auth_client, amazon):
    body = (await auth_client.post("/ads/apply", json={
        "rule": "Spend > 100 -> bid decrease 10%", "action": logic.ACTION_DECREASE_PCT,
        "amount": 10, "changes": [_change(old=15.0, new=13.5)]})).json()
    assert body["applied"] == 1 and body["rebased"] == []


def test_the_screen_sends_the_rules_action_and_amount_with_the_apply():
    start = PAGE.index('fetch("/ads/apply"')
    request = PAGE[start:start + 700]
    assert "action:" in request and "amount:" in request
