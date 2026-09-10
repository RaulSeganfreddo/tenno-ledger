from tenno_ledger.data.wiki import parse_extract, parse_module

SAMPLE_LUA = '''\
\t["Dual Skana"] = {
\t\tAttacks = {
\t\t\t{
\t\t\t\tAttackIndex = 1,
\t\t\t\tAttackName = "Normal Attack"
\t\t\t}
\t\t},
\t\tClass = "Sword",
\t\tInternalName = "/Lotus/Weapons/Tenno/Melee/DualSkana",
\t\tLink = "Dual Skana",
\t\tMastery = 2,
\t\tMaxRank = 30,
\t\tName = "Dual Skana",
\t\tSlot = "Melee"
\t},
\tSkana = {
\t\tClass = "Sword",
\t\tInternalName = "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword",
\t\tMastery = 0,
\t\tMaxRank = 30,
\t\tName = "Skana",
\t\tSlot = "Melee"
\t},
\t['Cantic Prism'] = {
\t\tClass = "Amp",
\t\tInternalName = "/Lotus/Weapons/Corpus/OperatorAmplifiers/Set1/Barrel/CorpAmpSet1BarrelPartA",
\t\tSlot = "Amp"
\t},
\tWithComponents = {
\t\tComponents = {
\t\t\t{
\t\t\t\tInternalName = "/Lotus/Types/Items/MiscItems/Rubedo",
\t\t\t\tName = "Rubedo"
\t\t\t}
\t\t},
\t\tInternalName = "/Lotus/WithComponents",
\t\tName = "WithComponents"
\t},
\tNested = {
\t\tWarframes = {
\t\t\tExcalibur = {
\t\t\t\tInternalName = "/Lotus/Powersuits/Excalibur/Excalibur",
\t\t\t\tMaxRank = 30,
\t\t\t\tName = "Excalibur",
\t\t\t\tType = "Warframe"
\t\t\t}
\t\t}
\t}
'''


def records_by_internal_name(lua: str) -> dict[str, object]:
    return {r.internal_name: r for r in parse_module(lua)}


def test_parse_module_extracts_all_entries() -> None:
    by_name = records_by_internal_name(SAMPLE_LUA)
    assert set(by_name) == {
        "/Lotus/Weapons/Tenno/Melee/DualSkana",
        "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword",
        "/Lotus/Weapons/Corpus/OperatorAmplifiers/Set1/Barrel/CorpAmpSet1BarrelPartA",
        "/Lotus/WithComponents",
        "/Lotus/Powersuits/Excalibur/Excalibur",
    }


def test_parse_module_bare_key_entry() -> None:
    skana = records_by_internal_name(SAMPLE_LUA)[
        "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword"
    ]
    assert skana.name == "Skana"
    assert skana.slot == "Melee"
    assert skana.class_ == "Sword"
    assert skana.mastery == 0
    assert skana.max_rank == 30
    assert skana.type is None
    assert skana.link is None


def test_parse_module_quoted_and_single_quoted_keys() -> None:
    by_name = records_by_internal_name(SAMPLE_LUA)
    dual = by_name["/Lotus/Weapons/Tenno/Melee/DualSkana"]
    assert dual.name == "Dual Skana"
    assert dual.mastery == 2
    assert dual.link == "Dual Skana"
    cantic = by_name[
        "/Lotus/Weapons/Corpus/OperatorAmplifiers/Set1/Barrel/CorpAmpSet1BarrelPartA"
    ]
    assert cantic.name is None
    assert cantic.slot == "Amp"
    assert cantic.max_rank is None


def test_parse_module_nested_sections() -> None:
    excalibur = records_by_internal_name(SAMPLE_LUA)[
        "/Lotus/Powersuits/Excalibur/Excalibur"
    ]
    assert excalibur.name == "Excalibur"
    assert excalibur.type == "Warframe"
    assert excalibur.max_rank == 30


def test_parse_module_skips_component_internal_names() -> None:
    by_name = records_by_internal_name(SAMPLE_LUA)
    assert "/Lotus/Types/Items/MiscItems/Rubedo" not in by_name
    assert by_name["/Lotus/WithComponents"].name == "WithComponents"


def test_parse_module_ignores_entries_without_internal_name() -> None:
    by_name = records_by_internal_name(SAMPLE_LUA)
    assert len(by_name) == 5


DUPLICATE_INTERNAL_LUA = '''\
\tWyrm = {
\t\tInternalName = "/Lotus/Types/Sentinels/SentinelPowersuits/WyrmPowerSuit",
\t\tLink = "Wyrm",
\t\tName = "Wyrm",
\t\tType = "Sentinel"
\t},
\t["Wyrm Prime"] = {
\t\tInternalName = "/Lotus/Types/Sentinels/SentinelPowersuits/WyrmPowerSuit",
\t\tLink = "Wyrm/Prime",
\t\tName = "Wyrm Prime",
\t\tType = "Sentinel"
\t}
'''


def test_parse_module_keeps_duplicate_internal_names_with_distinct_keys() -> None:
    records = parse_module(DUPLICATE_INTERNAL_LUA)
    by_link = {record.link: record for record in records}
    assert set(by_link) == {"Wyrm", "Wyrm/Prime"}
    assert by_link["Wyrm/Prime"].name == "Wyrm Prime"
    assert by_link["Wyrm/Prime"].internal_name == (
        "/Lotus/Types/Sentinels/SentinelPowersuits/WyrmPowerSuit"
    )


MASTERY_FLAG_LUA = '''\
\t["Corvas (Atmosphere)"] = {
\t\tInternalName = "/Lotus/Weapons/Tenno/Archwing/Primary/LaunchGrenade/ArchCannon",
\t\tLink = "Corvas",
\t\tName = "Corvas (Atmosphere)",
\t\tSlot = "Archgun (Atmosphere)",
\t\tMaxRank = 30,
\t\t_IgnoreInMasteryCount = true
\t},
\tCorvas = {
\t\tInternalName = "/Lotus/Weapons/Tenno/Archwing/Primary/LaunchGrenade/ArchCannon",
\t\tLink = "Corvas",
\t\tName = "Corvas",
\t\tSlot = "Archgun",
\t\tMaxRank = 30
\t},
\tOddity = {
\t\tInternalName = "/Lotus/Weapons/Tenno/Rifle/Oddity",
\t\tName = "Oddity",
\t\tMaxRank = 30,
\t\t_IgnoreInMasteryCount = false
\t}
'''


def test_parse_module_reads_the_mastery_ignore_flag() -> None:
    by_name = {record.name: record for record in parse_module(MASTERY_FLAG_LUA)}
    assert by_name["Corvas (Atmosphere)"].ignore_in_mastery_count is True
    # An absent field stays unknown instead of defaulting to a guess.
    assert by_name["Corvas"].ignore_in_mastery_count is None
    assert by_name["Oddity"].ignore_in_mastery_count is False


def test_parse_extract_reads_the_mastery_ignore_flag() -> None:
    record = parse_extract(
        {
            "module_key": "Corvas (Atmosphere)",
            "fields": {
                "InternalName": "/Lotus/Weapons/Tenno/Archwing/Primary/LaunchGrenade/ArchCannon",
                "Name": "Corvas (Atmosphere)",
                "_IgnoreInMasteryCount": "true",
            },
        }
    )
    assert record.ignore_in_mastery_count is True
