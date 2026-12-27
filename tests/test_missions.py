"""Tests for the mission module parser and the mastery source rules."""

import pytest

from tenno_ledger.data.missions import (
    build_mastery_sources,
    intrinsic_sources,
    star_chart_points,
)
from tenno_ledger.data.overrides import (
    MissionsWithoutMastery,
    Overrides,
    ReviewedIntrinsic,
    SourceAlias,
    StarChartMaximum,
)
from tenno_ledger.data.public_export import RegionRecord, parse_region
from tenno_ledger.data.wiki import (
    MissionModuleError,
    MissionRecord,
    parse_missions,
)
from tenno_ledger.models import MasterySource, MasterySourceKind

# Shaped like the real module: one row per line, a stray leading space,
# nested tables, comments, and more Lua after the table.
MODULE = r"""local MissionData = {
	["MissionTypes"] = {
		{ Name = "Survival", InternalName = "MT_SURVIVAL" },
	},
 	["MissionDetails"] = {
		-- { Name = "Old", Planet = "Earth", Type = "Survival", MasteryExp = 9, InternalName = "SolNode9" },
		--[[ { Name = "Older" },
		]]
		{ Name = "Alpha", Planet = "Earth", Type = "Survival", Enemy = {"Grineer", "Corpus"}, MasteryExp = 30, InternalName = "SolNode1", DSXPBonus = 0.12, IsHidden = true, Requirements = "Unlock [[A {B}]] -- first" },

		{ Name = 'Kuva\'s "Angel"', Planet = "Mars", Type = "Defense", MasteryExp = 0, InternalName = "" },
 		{ Name = "Beta", Planet = "Mars", Type = "Defense", MasteryExp = 0 }
 	},
	by = { Name = {} },
	vars = { 'MasteryExp', 'InternalName' },
}
"""

ROW = 'Name = "A", Planet = "Earth", Type = "Defense", MasteryExp = 1'


def module(body: str, tail: str = "") -> str:
    return f'return {{\n["MissionDetails"] = {{\n{body}\n}},\n{tail}}}\n'


def test_parse_missions_reads_every_row_of_the_table() -> None:
    assert parse_missions(MODULE) == [
        MissionRecord("SolNode1", "Alpha", "Earth", "Survival", 30),
        MissionRecord(None, "Kuva's \"Angel\"", "Mars", "Defense", 0),
        MissionRecord(None, "Beta", "Mars", "Defense", 0),
    ]


@pytest.mark.parametrize(
    ("lua", "message"),
    [
        ("return {}", "found 0"),
        (module(f"{{ {ROW} }},") * 2, "found 2"),
        (module(""), "no rows"),
        (module('{ Name = "A", Planet = "Earth", Type = "x" },'), "MasteryExp"),
        (module(f"{{ {ROW.replace('= 1', '= 1.5')} }},"), "MasteryExp"),
        (module(f"{{ {ROW.replace('= 1', '= -1')} }},"), "MasteryExp"),
        (module(f"{{ {ROW.replace('= 1', '= \"1\"')} }},"), "MasteryExp"),
        (module('{ Planet = "Earth", Type = "x", MasteryExp = 1 },'), "Name"),
        (module('{ Name = "A", Type = "x", MasteryExp = 1 },'), "Planet"),
        (module(f"{{ {ROW}, InternalName = 5 }},"), "InternalName"),
        (module(f"{{ {ROW}, MasteryExp = 2 }},"), "twice"),
        (module(f"{{ {ROW}, Other = 1 + 2 }},"), "unexpected Lua"),
        (module(f"{{ {ROW}, Other = nil }},"), "unexpected field value"),
        (module(f'["A"] = {{ {ROW} }},'), "expected a mission row"),
        (module(f"{{ {ROW} }} {{ {ROW} }},"), "after a row"),
        (module(f"{{ {ROW} Other = 1 }},"), "expected ','"),
        # A stray brace must not silently drop the rows that follow it.
        (module(f"{{ {ROW} }},\n}},\n{{ {ROW} }},"), "before its last row"),
        ('["MissionDetails"] = {\n{ ' + ROW + " },\n", "ends inside"),
        (module(f"{{ {ROW} }},\n--[[ {{ {ROW} }},"), "unexpected Lua"),
    ],
)
def test_parse_missions_fails_instead_of_dropping_rows(
    lua: str, message: str
) -> None:
    with pytest.raises(MissionModuleError, match=message):
        parse_missions(lua)


def test_parse_region_requires_every_field() -> None:
    raw = {"uniqueName": "SolNode1", "name": "Alpha", "systemName": "Earth"}
    assert parse_region(raw) == RegionRecord("SolNode1", "Alpha", "Earth")
    for field in raw:
        with pytest.raises(ValueError, match=field):
            parse_region({**raw, field: ""})


def mission(
    internal_name: str | None,
    points: int = 0,
    *,
    type: str = "Survival",
    name: str | None = None,
) -> MissionRecord:
    return MissionRecord(
        internal_name, name or f"wiki {internal_name}", "Wiki System", type, points
    )


def junction(internal_name: str, points: int = 1000) -> MissionRecord:
    return mission(internal_name, points, type="Solar Rail Junction")


def region(unique_name: str) -> RegionRecord:
    return RegionRecord(unique_name, f"de {unique_name}", "DE System")


def intrinsic(identifier: str) -> ReviewedIntrinsic:
    return ReviewedIntrinsic(
        identifier, "Piloting", "Railjack", 10, 1500, "reason", "evidence"
    )


def reviewed(
    maximum: int | None = 0,
    *,
    no_points: tuple[str, ...] = (),
    intrinsics: tuple[str, ...] = (),
    aliases: tuple[tuple[str, str], ...] = (),
) -> Overrides:
    return Overrides(
        missions_without_mastery=(
            (MissionsWithoutMastery(no_points, "reason", "evidence"),)
            if no_points
            else ()
        ),
        intrinsics=tuple(intrinsic(identifier) for identifier in intrinsics),
        source_aliases=tuple(
            SourceAlias(old, target, "reason", "evidence") for old, target in aliases
        ),
        star_chart_maximum=(
            None if maximum is None else StarChartMaximum(maximum, "r", "e")
        ),
    )


def by_id(sources) -> dict[str, MasterySource]:
    return {source.id: source for source in sources}


def test_sources_combine_wiki_regions_and_reviewed_entries() -> None:
    built = build_mastery_sources(
        [region("SolNode1"), region("SolNode3")],
        [mission("SolNode1", 30), junction("BJunction"), mission(None)],
        reviewed(
            1030,
            no_points=("SolNode3", "EventNode1"),
            intrinsics=("LPS_PILOTING",),
            aliases=(("OldJunction", "BJunction"),),
        ),
    )
    assert built.problems == ()
    assert [source.id for source in built.sources] == sorted(
        source.id for source in built.sources
    )
    sources = by_id(built.sources)
    node = sources["de:SolNode1"]
    assert (node.kind, node.name, node.group) == (
        MasterySourceKind.NODE,
        "wiki SolNode1",
        "Wiki System",
    )
    assert (node.max_level, node.points_per_level) == (1, 30)
    assert node.provenance["points_per_level"].source == "wiki"
    assert sources["de:BJunction"].kind is MasterySourceKind.JUNCTION
    assert [e.external_id for e in sources["de:BJunction"].external_ids] == [
        "BJunction",
        "OldJunction",
    ]
    from_region = sources["de:SolNode3"]
    assert (from_region.name, from_region.group) == ("de SolNode3", "DE System")
    assert from_region.points_per_level == 0
    assert {key: ref.source for key, ref in from_region.provenance.items()} == {
        "name": "de",
        "group": "de",
        "points_per_level": "reviewed",
    }
    bare = sources["de:EventNode1"]
    assert (bare.name, bare.group) == ("EventNode1", "Unknown")
    assert {ref.source for ref in bare.provenance.values()} == {"reviewed"}
    piloting = sources["de:LPS_PILOTING"]
    assert piloting.kind is MasterySourceKind.INTRINSIC
    assert (piloting.max_level, piloting.points_per_level) == (10, 1500)
    assert piloting.provenance["name"].source == "reviewed"
    assert star_chart_points(built.sources) == 1030


def test_problems_escape_control_characters_of_the_sources() -> None:
    built = build_mastery_sources(
        [], [mission("SolNode1", 5, name="a\x1b[2Jb\n\u202e")], reviewed(5)
    )
    assert len(built.problems) == 1
    assert "a\\x1b[2Jb\\n\\u202e" in built.problems[0]
    assert built.problems[0].isprintable()


def test_missions_without_points_may_share_or_lack_an_identifier() -> None:
    built = build_mastery_sources(
        [],
        [mission(None), mission("Toggle", name="on"), mission("Toggle", name="off")],
        reviewed(),
    )
    assert built.problems == ()
    assert [(s.id, s.name) for s in built.sources] == [("de:Toggle", "on")]


def test_wiki_row_wins_over_a_reviewed_mission_without_points() -> None:
    built = build_mastery_sources(
        [region("SolNode1")],
        [mission("SolNode1")],
        reviewed(no_points=("SolNode1",)),
    )
    assert built.problems == ()
    (source,) = built.sources
    assert source.name == "wiki SolNode1"
    assert source.provenance["name"].source == "wiki"


def test_junctions_need_no_region() -> None:
    built = build_mastery_sources([], [junction("AJunction")], reviewed(1000))
    assert built.problems == ()


@pytest.mark.parametrize(
    ("regions", "missions", "overrides", "message"),
    [
        ([], [mission(None, 5)], reviewed(), "has no identifier"),
        (
            ["SolNode1"],
            [mission("SolNode1"), mission("SolNode1", 5)],
            reviewed(),
            "shared by 2",
        ),
        ([], [mission("SolNode1", 5)], reviewed(5), "not in ExportRegions"),
        (["SolNode1"], [], reviewed(), "neither in the Wiki module"),
        (
            ["SolNode1"],
            [mission("SolNode1", 5)],
            reviewed(5, no_points=("SolNode1",)),
            "lists it with points",
        ),
        ([], [], reviewed(no_points=("A", "A")), "listed 2 times"),
        (
            [],
            [mission("LPS_X")],
            reviewed(intrinsics=("LPS_X",)),
            "Intrinsic LPS_X also exists",
        ),
        (
            ["LPS_X"],
            [],
            reviewed(intrinsics=("LPS_X",)),
            "Intrinsic LPS_X also exists",
        ),
        (
            [],
            [],
            reviewed(no_points=("LPS_X",), intrinsics=("LPS_X",)),
            "Intrinsic LPS_X also exists",
        ),
        (
            [],
            [mission("Old"), mission("New")],
            reviewed(aliases=(("Old", "New"),)),
            "alias Old also exists",
        ),
        (
            ["Old"],
            [mission("New")],
            reviewed(no_points=("Old",), aliases=(("Old", "New"),)),
            "alias Old also exists",
        ),
        ([], [], reviewed(aliases=(("Old", "Gone"),)), "which does not exist"),
        (["SolNode1"], [mission("SolNode1", 5)], reviewed(6), "add up to 5"),
        ([], [], reviewed(None), "no reviewed star_chart_maximum"),
    ],
)
def test_contradictions_are_reported(
    regions, missions, overrides, message: str
) -> None:
    built = build_mastery_sources([region(r) for r in regions], missions, overrides)
    assert any(message in problem for problem in built.problems), built.problems


def test_every_problem_is_listed() -> None:
    built = build_mastery_sources(
        [region("SolNode1")], [mission(None, 5)], reviewed(7)
    )
    assert len(built.problems) == 3


def test_intrinsic_sources_need_no_star_chart() -> None:
    sources = intrinsic_sources(reviewed(intrinsics=("LPS_B", "LPS_A")))
    assert [source.id for source in sources] == ["de:LPS_A", "de:LPS_B"]


@pytest.mark.parametrize(
    ("kind", "max_level", "points"),
    [
        (MasterySourceKind.NODE, 2, 1),
        (MasterySourceKind.JUNCTION, 2, 1),
        (MasterySourceKind.INTRINSIC, 0, 1),
        (MasterySourceKind.NODE, 1, -1),
    ],
)
def test_mastery_source_rejects_impossible_values(kind, max_level, points) -> None:
    with pytest.raises(ValueError):
        MasterySource("de:x", kind, "x", "x", max_level, points, (), {})
