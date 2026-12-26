"""Import credited ranks from a saved Warframe profile.

The player saves the public profile page in a browser and picks the file;
this module never contacts the network. Only the equipment affinity list
(XPInfo) is read: names, account identifiers, and every other profile
field are neither kept nor logged.

An import only raises ranks. It never replaces personal state, so it is a
separate operation from the personal-state restore.
"""

import html
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from tenno_ledger.db import (
    CatalogOverviewRow,
    create_backup,
    overview_by_external_id,
    overview_policy,
    raise_credited_rank,
    transaction,
)
from tenno_ledger.mastery import credited_rank_from_affinity, minimum_forma_count
from tenno_ledger.models import CreditGate, MasteryKind

# A real profile is around a megabyte; the limit only stops a wrong file
# from being loaded into memory.
MAX_PROFILE_BYTES = 32 * 1024 * 1024
# Real unique names stay well below this. Showing one extremely long line in
# the preview would freeze the window.
MAX_ITEM_TYPE_LENGTH = 256

_XP_INFO = re.compile(r'"XPInfo"\s*:\s*(?=\[)')
_TAG = re.compile(r"<[^<>]*>")


class ProfileImportError(Exception):
    """The profile could not be imported."""


class ProfileParseError(ProfileImportError):
    """The file does not contain a readable Warframe profile."""


@dataclass(frozen=True)
class ParsedProfile:
    """Lifetime affinity per Digital Extremes unique name."""

    affinity: Mapping[str, int]
    unreadable: int


@dataclass(frozen=True)
class RankChange:
    """One item whose credited rank the import would raise."""

    row: CatalogOverviewRow
    new_rank: int
    forma_count: int
    gilded: bool

    @property
    def assumes_gilded(self) -> bool:
        return self.gilded and not self.row.gilded

    @property
    def raises_forma(self) -> bool:
        return self.forma_count > self.row.forma_count


@dataclass(frozen=True)
class ImportPlan:
    """What an import would do, computed without writing anything."""

    changes: tuple[RankChange, ...]
    unchanged: int
    kept_higher: int
    not_counted: int
    unsupported: tuple[str, ...]
    unmatched: tuple[str, ...]
    unreadable: int


@dataclass(frozen=True)
class ImportResult:
    raised: int
    backup_path: Path


def read_profile_file(path: Path) -> str:
    """Read a saved profile, refusing files above the size limit."""
    with Path(path).open("rb") as handle:
        data = handle.read(MAX_PROFILE_BYTES + 1)
    if len(data) > MAX_PROFILE_BYTES:
        raise ProfileParseError(
            f"The file is larger than {MAX_PROFILE_BYTES // (1024 * 1024)} MB."
        )
    return data.decode("utf-8", errors="replace")


def parse_profile(text: str) -> ParsedProfile:
    """Extract the equipment affinity list from a saved profile.

    Accepts the JSON response itself or the HTML page a browser wraps
    around it. Entries without a usable identifier or affinity are
    counted, not guessed; a repeated identifier keeps its highest value.
    """
    entries = _find_xp_info(text)
    if entries is None:
        entries = _find_xp_info(html.unescape(_TAG.sub("", text)))
    if entries is None:
        raise ProfileParseError("The file has no readable equipment list (XPInfo).")
    affinity: dict[str, int] = {}
    unreadable = 0
    for entry in entries:
        item_type = entry.get("ItemType") if isinstance(entry, dict) else None
        value = entry.get("XP") if isinstance(entry, dict) else None
        if (
            not isinstance(item_type, str)
            or not 0 < len(item_type) <= MAX_ITEM_TYPE_LENGTH
            or isinstance(value, bool)
            or not isinstance(value, int)
            or value < 0
        ):
            unreadable += 1
            continue
        affinity[item_type] = max(value, affinity.get(item_type, 0))
    if not affinity:
        raise ProfileParseError("The equipment list (XPInfo) has no readable items.")
    return ParsedProfile(affinity=affinity, unreadable=unreadable)


def _find_xp_info(text: str) -> list | None:
    """The XPInfo list, or None when no complete one is present.

    The search stops at the first list that does not decode, so hostile
    input cannot make it rescan the same text again and again.
    """
    decoder = json.JSONDecoder()
    found: list | None = None
    position = 0
    while (match := _XP_INFO.search(text, position)) is not None:
        try:
            value, position = decoder.raw_decode(text, match.end())
        except (ValueError, RecursionError):
            return found
        if found is not None and value != found:
            raise ProfileParseError(
                "The file has more than one equipment list (XPInfo)."
            )
        found = value
    return found


def plan_import(connection, profile: ParsedProfile) -> ImportPlan:
    """Compare a profile with stored progress without writing anything."""
    rows = overview_by_external_id(connection, "de")
    changes: list[RankChange] = []
    unsupported: list[str] = []
    unmatched: list[str] = []
    unchanged = kept_higher = not_counted = 0
    for item_type, affinity in profile.affinity.items():
        row = rows.get(item_type)
        policy = overview_policy(row) if row is not None else None
        if row is None or policy is None:
            unmatched.append(item_type)
            continue
        if policy.kind is MasteryKind.NONE:
            not_counted += 1
            continue
        rank = credited_rank_from_affinity(policy, affinity)
        if rank is None:
            unsupported.append(item_type)
        elif rank == row.highest_credited_rank:
            unchanged += 1
        elif rank < row.highest_credited_rank:
            kept_higher += 1
        else:
            changes.append(
                RankChange(
                    row=row,
                    new_rank=rank,
                    forma_count=max(
                        row.forma_count, minimum_forma_count(policy, rank)
                    ),
                    gilded=row.gilded or policy.credit_gate is CreditGate.GILDED,
                )
            )
    changes.sort(key=lambda change: (change.row.name.casefold(), change.row.item_id))
    return ImportPlan(
        changes=tuple(changes),
        unchanged=unchanged,
        kept_higher=kept_higher,
        not_counted=not_counted,
        unsupported=tuple(sorted(unsupported)),
        unmatched=tuple(sorted(unmatched)),
        unreadable=profile.unreadable,
    )


def apply_import(connection, plan: ImportPlan, backups_dir: Path) -> ImportResult:
    """Back up the database, then raise every planned rank atomically.

    Stored values are read again inside the transaction, so a plan that
    went stale can never lower a rank. Any failure rolls everything back.
    """
    if not plan.changes:
        raise ProfileImportError("There is nothing to import.")
    backup_path = create_backup(connection, backups_dir)
    with transaction(connection):
        raised = sum(
            raise_credited_rank(
                connection,
                change.row,
                rank=change.new_rank,
                forma_count=change.forma_count,
                gilded=change.gilded,
            )
            for change in plan.changes
        )
    return ImportResult(raised=raised, backup_path=backup_path)
