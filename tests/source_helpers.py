"""Synthetic Mastery sources, catalogs, and profiles for the v0.3 tests.

The catalog is the sample one of ui_helpers plus a few sources of every
kind. Every profile is made up: no real account data is checked in.
"""

import json

from tenno_ledger.models import (
    ExternalId,
    MasterySource,
    MasterySourceKind,
    SourceReference,
)
from tenno_ledger.services.catalog import InstallResult, install_bundled_catalog
from tenno_ledger.snapshot import (
    ReductionReview,
    SourceMetadata,
    build_snapshot,
    serialize,
)

from ui_helpers import sample_items

NODE = "de:SolNode1"  # 24 points
FREE_NODE = "de:SolNode2"  # a known mission without Mastery
JUNCTION = "de:EarthToVenusJunction"
MOVED_JUNCTION = "de:ErisToSednaJunction"  # with an alias
PILOTING = "de:LPS_PILOTING"
RIDING = "de:LPS_DRIFT_RIDING"


def make_source(
    identifier: str,
    kind: MasterySourceKind = MasterySourceKind.NODE,
    *,
    name: str | None = None,
    group: str = "Earth",
    max_level: int = 1,
    points: int = 24,
    aliases: tuple[str, ...] = (),
) -> MasterySource:
    return MasterySource(
        id=f"de:{identifier}",
        kind=kind,
        name=identifier if name is None else name,
        group=group,
        max_level=max_level,
        points_per_level=points,
        external_ids=tuple(
            ExternalId("de", value) for value in (identifier, *aliases)
        ),
        provenance={"name": SourceReference("wiki", identifier)},
    )


def sample_sources() -> list[MasterySource]:
    junction = MasterySourceKind.JUNCTION
    intrinsic = MasterySourceKind.INTRINSIC
    return [
        make_source("SolNode1", name="Gaia"),
        make_source("SolNode2", name="Relay", points=0),
        make_source(
            "EarthToVenusJunction", junction, name="Venus Junction", points=1000
        ),
        make_source(
            "ErisToSednaJunction",
            junction,
            name="Sedna Junction",
            group="Eris",
            points=1000,
            aliases=("PlutoToSednaJunction",),
        ),
        make_source(
            "LPS_PILOTING",
            intrinsic,
            name="Piloting",
            group="Railjack",
            max_level=10,
            points=1500,
        ),
        make_source(
            "LPS_DRIFT_RIDING",
            intrinsic,
            name="Riding",
            group="Drifter",
            max_level=10,
            points=1500,
        ),
    ]


def catalog_text(
    sources: list[MasterySource] | None = None,
    *,
    items: list | None = None,
    review: ReductionReview | None = None,
) -> str:
    metadata = SourceMetadata(
        name="de-public-export",
        url="https://example.invalid/manifest",
        revision="r1",
        retrieved_at="2026-08-26T00:00:00Z",
        sha256="abc",
    )
    return serialize(
        build_snapshot(
            sample_items() if items is None else items,
            [metadata],
            generated_at="2026-08-26T12:00:00Z",
            reduction_review=review,
            mastery_sources=sample_sources() if sources is None else sources,
        )
    )


def install_source_catalog(
    conn, sources: list[MasterySource] | None = None, **options
) -> InstallResult:
    return install_bundled_catalog(
        conn, snapshot_text=catalog_text(sources, **options)
    )


def mission(tag: str, completes: int = 1, **extra) -> dict:
    return {"Completes": completes, "Tag": tag, **extra}


def full_profile(
    *entries: tuple[str, int],
    missions: object = (),
    skills: object = None,
    level: object = None,
    drop: tuple[str, ...] = (),
) -> str:
    """A response with equipment, missions, Intrinsics, and Stats decoys."""
    record = {
        "AccountId": {"$oid": "0" * 24},
        "DisplayName": "Test Tenno",
        "PlayerLevel": level,
        "LoadOutInventory": {
            "XPInfo": [
                {"ItemType": item_type, "XP": xp} for item_type, xp in entries
            ]
        },
        "Missions": list(missions) if isinstance(missions, tuple) else missions,
        "PlayerSkills": {} if skills is None else skills,
    }
    for key in drop:
        del record[key]
    stats = {
        "Missions": [{"type": "SolNode2", "highScore": 5}],
        "PlayerLevel": 999,
        "PlayerSkills": {"LPS_PILOTING": 10},
    }
    return json.dumps({"Results": [record], "Stats": stats})


def personal_rows(conn) -> dict[str, list[tuple]]:
    """Every personal row, byte for byte."""
    return {
        table: [
            tuple(row)
            for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1")
        ]
        for table in (
            "user_item_progress",
            "user_source_progress",
            "profile_import_state",
        )
    }


def source_progress(conn) -> dict[str, tuple[int, int]]:
    return {
        row["source_id"]: (row["level"], row["steel_path"])
        for row in conn.execute("SELECT * FROM user_source_progress")
    }


def seed_source_progress(conn) -> None:
    """A completed node, a ranked Intrinsic, an unresolved row, and a state."""
    conn.executemany(
        "INSERT INTO user_source_progress (source_id, level, steel_path, "
        "last_known_name, last_known_kind, updated_at) "
        "VALUES (?, ?, ?, ?, ?, '2026-08-26T00:00:00Z')",
        [
            (NODE, 1, 0, "Gaia", "node"),
            (PILOTING, 4, 0, "Piloting", "intrinsic"),
            ("de:Gone", 1, 1, "Gone", "node"),
        ],
    )
    conn.execute(
        "INSERT INTO profile_import_state VALUES "
        "(1, '2026-08-26T00:00:00Z', 2, 3, 4)"
    )


def record_import(conn) -> None:
    """The stored import state that marks by hand require."""
    conn.execute(
        "INSERT OR REPLACE INTO profile_import_state VALUES "
        "(1, '2026-08-26T00:00:00Z', 0, 0, 0)"
    )


def set_stored(conn, source_id: str, *values: int) -> None:
    """level, steel_path, marked_level, marked_steel_path as they are stored."""
    conn.execute(
        "INSERT OR REPLACE INTO user_source_progress (source_id, level, "
        "steel_path, marked_level, marked_steel_path, updated_at) "
        "VALUES (?, ?, ?, ?, ?, '2026-08-26T00:00:00Z')",
        (source_id, *values),
    )


def stored_values(conn) -> dict[str, tuple[int, int, int, int]]:
    return {
        row["source_id"]: (
            row["level"],
            row["steel_path"],
            row["marked_level"],
            row["marked_steel_path"],
        )
        for row in conn.execute("SELECT * FROM user_source_progress")
    }
