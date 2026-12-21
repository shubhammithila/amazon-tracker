"""Family merges: a child ASIN put back into its product family by the owner.

`family_of` is the ONE place a child is mapped to the parent it is grouped under, so a merge
applies to the Profit tab, Projections, FBA stock and the Shipment plan alike.
"""
from __future__ import annotations

from sqlalchemy import select

from app.models import FamilyMerge


def family_of(child: str, parent: str | None, merges: dict[str, str]) -> str:
    """The parent a child is grouped under: the owner's merge, else Amazon's parent, else itself."""
    return merges.get(child) or parent or child


async def load(db) -> dict[str, str]:
    """child ASIN -> family parent ASIN, for every stored merge."""
    rows = (await db.execute(select(FamilyMerge.child_asin, FamilyMerge.family_parent_asin))).all()
    return {c: p for c, p in rows}
