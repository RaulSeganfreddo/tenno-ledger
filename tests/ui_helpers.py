"""Shared seeding helpers for GUI and overview tests.

The sample catalog mirrors the data-contract policy table:
weapons 30x100, Warframes 30x200, rank-40 weapon 40x100
(forma_plus_two), gilding-gated modular item 30x100 (gilded), and one
uncounted entry with kind "none".
"""

from tenno_ledger.models import (
    CatalogItem,
    CreditGate,
    ExternalId,
    MasteryKind,
    MasteryPolicy,
    RankUnlock,
    SourceReference,
)
from tenno_ledger.services.catalog import install_bundled_catalog
from tenno_ledger.snapshot import SourceMetadata, build_snapshot, serialize

ITEM_ALPHA = "de:/Lotus/Items/Alpha"  # weapon 30x100
ITEM_BRAVO = "de:/Lotus/Items/Bravo"  # warframe 30x200
ITEM_GAMMA = "de:/Lotus/Items/Gamma"  # rank-40 weapon 40x100
ITEM_DELTA = "de:/Lotus/Items/Delta"  # kind none, not counted
ITEM_EPSILON = "de:/Lotus/Items/Epsilon"  # gilding-gated 30x100
GHOST = "ghost:unresolved"

POLICY_WEAPON = MasteryPolicy(
    MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
)
POLICY_WARFRAME = MasteryPolicy(
    MasteryKind.PER_RANK, 30, 200, CreditGate.NONE, RankUnlock.FIXED
)
POLICY_RANK40 = MasteryPolicy(
    MasteryKind.PER_RANK, 40, 100, CreditGate.NONE, RankUnlock.FORMA_PLUS_TWO
)
POLICY_GILDED = MasteryPolicy(
    MasteryKind.PER_RANK, 30, 100, CreditGate.GILDED, RankUnlock.FIXED
)
POLICY_NONE = MasteryPolicy(
    MasteryKind.NONE, 0, 0, CreditGate.NONE, RankUnlock.FIXED
)


def item(
    item_id: str,
    name: str,
    category: str,
    policy: MasteryPolicy,
    counted: bool,
) -> CatalogItem:
    return CatalogItem(
        id=item_id,
        name=name,
        category=category,
        mastery_policy=policy,
        is_mastery_counted=counted,
        is_modular=False,
        external_ids=(ExternalId("de", item_id, name),),
        provenance={"name": SourceReference("de", item_id)},
    )


def sample_items() -> list[CatalogItem]:
    return [
        item(ITEM_ALPHA, "Alpha", "primary", POLICY_WEAPON, True),
        item(ITEM_BRAVO, "Bravo", "warframe", POLICY_WARFRAME, True),
        item(ITEM_GAMMA, "Gamma", "weapon", POLICY_RANK40, True),
        item(ITEM_DELTA, "Delta", "misc", POLICY_NONE, False),
        item(ITEM_EPSILON, "Epsilon", "modular", POLICY_GILDED, True),
    ]


def install_sample_catalog(conn) -> None:
    """Install the sample catalog (idempotent by snapshot hash)."""
    source = SourceMetadata(
        name="de-public-export",
        url="https://example.invalid/manifest",
        revision="r1",
        retrieved_at="2026-08-26T00:00:00Z",
        sha256="abc",
    )
    snapshot = build_snapshot(
        sample_items(),
        [source],
        generated_at="2026-08-26T12:00:00Z",
    )
    install_bundled_catalog(conn, snapshot_text=serialize(snapshot))


def seed_progress(conn) -> None:
    """Standard personal progress on top of the sample catalog.

    Alpha mastered and owned; Bravo partially ranked, not owned; Gamma
    mastered at rank 40 with five Forma and owned; Delta and Epsilon
    without progress rows.
    """
    from tenno_ledger.db import upsert_progress
    from tenno_ledger.models import UserItemProgress

    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_ALPHA, highest_credited_rank=30, owned=True, crafted=True
        ),
        policy=POLICY_WEAPON,
    )
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_BRAVO, highest_credited_rank=10),
        policy=POLICY_WARFRAME,
    )
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_GAMMA,
            highest_credited_rank=40,
            owned=True,
            crafted=True,
            gilded=True,
            forma_count=5,
        ),
        policy=POLICY_RANK40,
    )


def add_unresolved(conn, name: str = "Ghost") -> None:
    """Add personal progress whose catalog identity is missing."""
    from tenno_ledger.db import upsert_progress
    from tenno_ledger.models import UserItemProgress

    upsert_progress(
        conn,
        UserItemProgress(item_id=GHOST, highest_credited_rank=40, owned=True),
    )
    conn.execute(
        "UPDATE user_item_progress SET last_known_name = ?, "
        "last_known_category = 'warframe' WHERE item_id = ?",
        (name, GHOST),
    )
