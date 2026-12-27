"""Import credited ranks and levels from a saved Warframe profile.

The player saves the public profile page in a browser and picks the file;
this module never contacts the network. Only the equipment affinity list
(XPInfo), the completed missions (Missions), the Intrinsics (PlayerSkills),
and the Mastery Rank (PlayerLevel, a check that is never stored) are read:
names, account identifiers, and every other profile field are neither kept
nor logged.

An import only raises ranks and levels. It never replaces personal state,
so it is a separate operation from the personal-state restore. Marks the
player made by hand become confirmed when the profile reports them; the ones
it does not report are removed only when the player asks for it.
"""

import html
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from tenno_ledger.db import (
    CatalogOverviewRow,
    ProfileImportState,
    SourceOverviewRow,
    create_backup,
    credited_equipment_mastery,
    credited_source_mastery,
    get_profile_import_state,
    has_mastery_sources,
    overview_by_external_id,
    overview_policy,
    raise_credited_rank,
    raise_source_progress,
    remove_source_marks,
    replace_profile_import_state,
    source_marks,
    sources_by_external_id,
    transaction,
)
from tenno_ledger.mastery import (
    credited_rank_from_affinity,
    earned_mastery,
    minimum_forma_count,
    rank_for_points,
    source_earned,
)
from tenno_ledger.models import CreditGate, MasteryKind, MasterySourceKind
from tenno_ledger.timeutil import utc_now

# A real profile is around a megabyte; the limit only stops a wrong file
# from being loaded into memory.
MAX_PROFILE_BYTES = 32 * 1024 * 1024
# Real unique names stay well below this. Showing one extremely long line in
# the preview would freeze the window.
MAX_ITEM_TYPE_LENGTH = 256
# Far above any real Mastery Rank; a larger one is not used as a check.
MAX_PLAYER_LEVEL = 1_000_000

# Why the sources of a profile are not updated, as the preview words it.
NO_PROFILE_RECORD = "The file has no readable profile record."
NO_MISSIONS = "The profile has no readable list of missions (Missions)."
NO_INTRINSICS = "The profile has no readable Intrinsics (PlayerSkills)."
NO_CATALOG_SOURCES = (
    "The installed catalog has no Star Chart, Junction, or Intrinsic data."
)

_XP_INFO = re.compile(r'"XPInfo"\s*:\s*(?=\[)')
_RESULTS = re.compile(r'"Results"\s*:\s*(?=\[)')
_TAG = re.compile(r"<[^<>]*>")


class ProfileImportError(Exception):
    """The profile could not be imported."""


class ProfileParseError(ProfileImportError):
    """The file does not contain a readable Warframe profile."""


@dataclass(frozen=True)
class ProfileSources:
    """Completed missions and Intrinsic levels, by the game's identifiers."""

    missions: Mapping[str, bool]  # completed Tag -> also on the Steel Path
    intrinsics: Mapping[str, int]
    unreadable: int = 0


@dataclass(frozen=True)
class ParsedProfile:
    """Lifetime affinity per Digital Extremes unique name, and the sources.

    sources is None when the file does not give both lists; sources_problem
    then says why.
    """

    affinity: Mapping[str, int]
    unreadable: int  # equipment entries
    sources: ProfileSources | None = None
    sources_problem: str = NO_PROFILE_RECORD
    player_level: int | None = None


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
class SourceChange:
    """One non-item source whose stored progress the import would raise."""

    row: SourceOverviewRow
    level: int  # as the profile gives it
    steel_path: bool

    @property
    def new_level(self) -> int:
        """The level confirmed after the import; marks are not part of it."""
        return max(self.level, self.row.confirmed_level)

    @property
    def new_steel_path(self) -> bool:
        return self.steel_path or self.row.confirmed_steel_path


@dataclass(frozen=True)
class UnconfirmedMark:
    """What stays only marked on one source once the import is applied."""

    source_id: str
    name: str | None
    kind: str | None  # a hint from a backup when the catalog lacks the source
    group: str | None
    max_level: int | None
    level: int  # 0 when there is no level mark left
    steel_path: bool


@dataclass(frozen=True)
class ImportPlan:
    """What an import would do, computed without writing anything."""

    changes: tuple[RankChange, ...]
    unchanged: int
    kept_higher: int
    not_counted: int
    unsupported: tuple[str, ...]
    unmatched: tuple[str, ...]
    unreadable: int  # entries of every list that was read
    source_changes: tuple[SourceChange, ...] = ()
    unknown_sources: tuple[str, ...] = ()
    sources_skipped: str | None = None  # why the sources are left alone
    changes_state: bool = False  # no import state yet, or other counts
    player_level: int | None = None
    reached_rank: int | None = None  # by the points after this import
    unconfirmed: tuple[UnconfirmedMark, ...] = ()

    @property
    def offers_import(self) -> bool:
        """Whether importing changes anything while the marks are kept."""
        return bool(self.changes or self.source_changes or self.changes_state)

    def offers(self, remove_unconfirmed: bool) -> bool:
        """Whether importing changes anything, given what happens to marks."""
        return self.offers_import or (remove_unconfirmed and bool(self.unconfirmed))

    @property
    def missing_mastery(self) -> bool:
        """The points reach less than the profile's own rank."""
        return (
            self.player_level is not None
            and self.reached_rank is not None
            and self.reached_rank < self.player_level
        )

    @property
    def state_counts(self) -> tuple[int, int, int]:
        """unmatched_items, unmatched_sources, unreadable, as stored."""
        return (
            len(self.unmatched) + len(self.unsupported),
            len(self.unknown_sources),
            self.unreadable,
        )


@dataclass(frozen=True)
class ImportResult:
    raised: int
    backup_path: Path
    sources_raised: int = 0
    marks_removed: int = 0  # sources that lost an unconfirmed mark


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
    """Extract the affinity list and the sources from a saved profile.

    Accepts the JSON response itself or the HTML page a browser wraps
    around it. Entries without a usable identifier or value are counted,
    not guessed; a repeated identifier keeps its highest value. Only the
    equipment list is required: without the rest, the sources are None.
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
    records = _find_records(text) or _find_records(
        html.unescape(_TAG.sub("", text))
    )
    if len(records) != 1:  # none, or two different ones
        return ParsedProfile(affinity=affinity, unreadable=unreadable)
    record = records[0]
    sources, problem = _read_sources(record)
    level = record.get("PlayerLevel")
    return ParsedProfile(
        affinity=affinity,
        unreadable=unreadable,
        sources=sources,
        sources_problem=problem,
        player_level=(
            level if _is_count(level) and level <= MAX_PLAYER_LEVEL else None
        ),
    )


def _find_records(text: str) -> list[dict]:
    """The different profile records in the text's Results lists, at most two.

    Stats repeats some of the record's key names, so values are only ever
    taken from inside Results. Like the equipment search, this stops at the
    first list that does not decode. The caller refuses two records.
    """
    decoder = json.JSONDecoder()
    found: list[dict] = []
    position = 0
    while (match := _RESULTS.search(text, position)) is not None:
        try:
            value, position = decoder.raw_decode(text, match.end())
        except (ValueError, RecursionError):
            break
        if len(value) != 1 or not _is_profile_record(value[0]):
            continue
        if value[0] not in found:
            found.append(value[0])
        if len(found) == 2:
            break
    return found


def _is_profile_record(value) -> bool:
    inventory = value.get("LoadOutInventory") if isinstance(value, dict) else None
    return isinstance(inventory, dict) and isinstance(inventory.get("XPInfo"), list)


def _read_sources(record: dict) -> tuple[ProfileSources | None, str]:
    """The record's sources, or None and why they cannot be read."""
    raw_missions = record.get("Missions")
    if not isinstance(raw_missions, list):
        return None, NO_MISSIONS
    raw_skills = record.get("PlayerSkills")
    if not isinstance(raw_skills, dict):
        return None, NO_INTRINSICS
    unreadable = 0
    missions: dict[str, bool] = {}
    for entry in raw_missions:
        if not isinstance(entry, dict):
            unreadable += 1
            continue
        tag = entry.get("Tag")
        completes = entry.get("Completes")
        tier = entry.get("Tier")
        if (
            not _is_identifier(tag)
            or not _is_count(completes)
            or not (tier is None or (_is_count(tier) and tier == 1))
        ):
            unreadable += 1
        elif completes > 0:
            missions[tag] = missions.get(tag, False) or tier == 1
    intrinsics: dict[str, int] = {}
    for key, level in raw_skills.items():
        if key.startswith("LPP_"):  # unspent points
            continue
        if not _is_identifier(key) or not _is_count(level):
            unreadable += 1
            continue
        intrinsics[key] = level
    return ProfileSources(missions, intrinsics, unreadable), ""


def _is_identifier(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_ITEM_TYPE_LENGTH


def _is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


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
    plan = ImportPlan(
        changes=tuple(changes),
        unchanged=unchanged,
        kept_higher=kept_higher,
        not_counted=not_counted,
        unsupported=tuple(sorted(unsupported)),
        unmatched=tuple(sorted(unmatched)),
        unreadable=profile.unreadable,
    )
    if not has_mastery_sources(connection):
        return replace(plan, sources_skipped=NO_CATALOG_SOURCES)
    if profile.sources is None:
        return replace(plan, sources_skipped=profile.sources_problem)
    return _plan_sources(connection, plan, profile.sources, profile.player_level)


def _plan_sources(
    connection,
    plan: ImportPlan,
    sources: ProfileSources,
    player_level: int | None,
) -> ImportPlan:
    """Add the source changes, counts, and rank check to an equipment plan."""
    rows = sources_by_external_id(connection, "de")
    # Aliases lead several identifiers to one source: merge by source.
    wanted: dict[str, tuple[SourceOverviewRow, int, bool]] = {}

    def want(row: SourceOverviewRow, level: int, steel_path: bool) -> None:
        _, old_level, old_steel_path = wanted.get(row.source_id, (row, 0, False))
        wanted[row.source_id] = (
            row,
            max(level, old_level),
            steel_path or old_steel_path,
        )

    unknown: set[str] = set()
    too_high = 0
    for tag, steel_path in sources.missions.items():
        row = rows.get(tag)
        if row is None or row.kind is MasterySourceKind.INTRINSIC:
            unknown.add(tag)
        elif row.points_per_level > 0:
            want(row, 1, steel_path)
    for key, level in sources.intrinsics.items():
        row = rows.get(key)
        if row is None or row.kind is not MasterySourceKind.INTRINSIC:
            if level > 0:
                unknown.add(key)
        elif level > row.max_level:
            too_high += 1  # never capped
        elif level > 0:
            want(row, level, False)
    source_changes = [
        SourceChange(row=row, level=level, steel_path=steel_path)
        for row, level, steel_path in wanted.values()
        if level > row.confirmed_level
        or (steel_path and not row.confirmed_steel_path)
    ]
    kind_order = list(MasterySourceKind)
    source_changes.sort(
        key=lambda change: (
            kind_order.index(change.row.kind),
            change.row.group.casefold(),
            change.row.name.casefold(),
            change.row.source_id,
        )
    )
    plan = replace(
        plan,
        source_changes=tuple(source_changes),
        unknown_sources=tuple(sorted(unknown)),
        unreadable=plan.unreadable + sources.unreadable + too_high,
        player_level=player_level,
        unconfirmed=_unconfirmed_marks(connection, wanted),
    )
    stored = get_profile_import_state(connection)
    return replace(
        plan,
        changes_state=stored is None or _counts(stored) != plan.state_counts,
        reached_rank=rank_for_points(_points_after(connection, plan)),
    )


def _unconfirmed_marks(
    connection, wanted: Mapping[str, tuple[SourceOverviewRow, int, bool]]
) -> tuple[UnconfirmedMark, ...]:
    """The marks that go beyond what is confirmed after this import."""
    unconfirmed: list[UnconfirmedMark] = []
    for mark in source_marks(connection):
        _, level, steel_path = wanted.get(mark.source_id, (None, 0, False))
        level_mark = mark.marked_level
        if level_mark <= max(level, mark.confirmed_level):
            level_mark = 0
        steel_path_mark = mark.marked_steel_path and not (
            steel_path or mark.confirmed_steel_path
        )
        if level_mark or steel_path_mark:
            unconfirmed.append(
                UnconfirmedMark(
                    source_id=mark.source_id,
                    name=mark.name,
                    kind=mark.kind,
                    group=mark.group,
                    max_level=mark.max_level,
                    level=level_mark,
                    steel_path=steel_path_mark,
                )
            )
    unconfirmed.sort(
        key=lambda mark: (
            (mark.group or "").casefold(),
            (mark.name or "").casefold(),
            mark.source_id,
        )
    )
    return tuple(unconfirmed)


def _counts(state: ProfileImportState) -> tuple[int, int, int]:
    return (state.unmatched_items, state.unmatched_sources, state.unreadable)


def _points_after(connection, plan: ImportPlan) -> int:
    """All credited points once the plan is applied, without any mark."""
    points = credited_equipment_mastery(connection)
    points += credited_source_mastery(connection)
    # An item listed under two identifiers is only raised once.
    ranks: dict[str, RankChange] = {}
    for change in plan.changes:
        best = ranks.get(change.row.item_id)
        if best is None or change.new_rank > best.new_rank:
            ranks[change.row.item_id] = change
    for change in ranks.values():
        if change.row.is_mastery_counted:
            policy = overview_policy(change.row)
            points += earned_mastery(policy, change.new_rank) - earned_mastery(
                policy, change.row.highest_credited_rank
            )
    for change in plan.source_changes:
        row = change.row
        rule = (row.kind, row.max_level, row.points_per_level)
        points += (
            source_earned(*rule, change.new_level, change.new_steel_path)
            - row.confirmed_mastery
        )
    return points


def apply_import(
    connection,
    plan: ImportPlan,
    backups_dir: Path,
    *,
    remove_unconfirmed: bool = False,
) -> ImportResult:
    """Back up the database, then write every planned change atomically.

    Stored values are read again inside the transaction, so a plan that
    went stale can never lower a rank or a level. remove_unconfirmed also
    drops the marks the plan lists as unconfirmed, never confirmed progress.
    The import state is only written when something or a count actually
    changes. Any failure rolls everything back.
    """
    if not plan.offers(remove_unconfirmed):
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
        sources_raised = sum(
            raise_source_progress(
                connection,
                change.row,
                level=change.level,
                steel_path=change.steel_path,
            )
            for change in plan.source_changes
        )
        marks_removed = 0
        if remove_unconfirmed:
            marks_removed = sum(
                remove_source_marks(
                    connection,
                    mark.source_id,
                    marked_level=mark.level,
                    marked_steel_path=mark.steel_path,
                )
                for mark in plan.unconfirmed
            )
        if plan.sources_skipped is None:
            stored = get_profile_import_state(connection)
            if (
                raised
                or sources_raised
                or marks_removed
                or stored is None
                or _counts(stored) != plan.state_counts
            ):
                replace_profile_import_state(
                    connection,
                    ProfileImportState(utc_now(), *plan.state_counts),
                )
    return ImportResult(
        raised=raised,
        backup_path=backup_path,
        sources_raised=sources_raised,
        marks_removed=marks_removed,
    )
