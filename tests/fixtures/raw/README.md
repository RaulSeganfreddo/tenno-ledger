# Raw data-source fixtures

Small slices of the two data sources, retrieved on 2026-08-26:

- `weapon_*.json`, `warframe_*.json`, `archwing_*.json`, `necramech_*.json`,
  `companion_*.json`, `part_*.json`, `sentinel_weapon_*.json`,
  `exalted_*.json` — Digital Extremes Public Export records, stored verbatim
  (pretty-printed UTF-8) exactly as they appear in the source manifest.
- `wiki_*.json` — structured extracts from Warframe Wiki data modules. Each
  file is one item entry parsed from Lua module source, carrying the module
  page title, revision ID, and revision timestamp as provenance. The `fields`
  values are cleaned of Lua trailing commas and surrounding quotes; the
  `flat_field_names` list records every scalar field the source entry had.

These files are the offline test input for the normalization pipeline.

## Rights

The license of this repository does not cover these files:

- The Public Export records are game data that belongs to Digital Extremes.
- The `wiki_*.json` extracts come from the
  [Warframe Wiki](https://wiki.warframe.com) and its contributors, under
  [CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/). Each
  file names its source page and revision, and was changed only as described
  above.

## Source retrieval

### Public Export

| Manifest | URL | SHA-256 |
|---|---|---|
| ExportWeapons_en.json | `https://content.warframe.com/PublicExport/Manifest/ExportWeapons_en.json!00_zwapa0tHPowLsyegwAU-zw` | `b22a401a96601bec...` (see `_manifests.json`) |
| ExportWarframes_en.json | `https://content.warframe.com/PublicExport/Manifest/ExportWarframes_en.json!00_gFCc6M4iI-LF11CBMzq4FQ` | see `_manifests.json` |
| ExportSentinels_en.json | `https://content.warframe.com/PublicExport/Manifest/ExportSentinels_en.json!00_8iGr2T9MTskXt5zeKEVNmQ` | see `_manifests.json` |

The index (`https://origin.warframe.com/PublicExport/index_en.txt.lzma`, 16
entries) maps manifest names to their current hash suffix; hashes change on
every game update, so the index must always be fetched first.

Full manifests are large (837 weapon records) and are never checked in whole;
only the slices above are kept.

### Warframe Wiki modules

Module content was retrieved through `action=parse&prop=wikitext`; revisions
through `prop=revisions&rvprop=ids|timestamp` (content is not available via
`rvprop` on this wiki — see quirks below). The modules used:

| Module | Revision |
|---|---|
| Module:Weapons/data/primary | 2802012 @ 2026-08-24T15:13:54Z |
| Module:Weapons/data/melee | 2803537 @ 2026-08-26T02:07:35Z |
| Module:Weapons/data/misc | 2797735 @ 2026-08-09T20:26:28Z |
| Module:Weapons/data/modular | 2788357 @ 2026-06-24T05:21:57Z |
| Module:Weapons/data/companion | 2795006 @ 2026-07-22T02:59:59Z |
| Module:Warframes/data | 2803357 @ 2026-08-25T22:03:14Z |
| Module:Companions/data | 2730571 @ 2026-02-15T16:16:27Z |
| Module:Vehicles/data | 2655569 @ 2025-01-09T18:29:17Z |

Per-fixture revision IDs are recorded inside each `wiki_*.json` file.

## Record inventory

### Public Export records

| Fixture | Represents | Why it is interesting |
|---|---|---|
| weapon_skana.json | standard melee | baseline per-rank weapon |
| weapon_braton.json | standard primary | baseline LongGuns |
| warframe_excalibur.json | Warframe | 200-points-per-rank family |
| archwing_odonata.json | Archwing | `<ARCHWING> ` display-name prefix quirk |
| necramech_voidrig.json | Necramech | rank-40 policy; suspicious `masteryReq: 0` |
| companion_taxon.json | Companion | no `masteryReq` field at all in ExportSentinels |
| weapon_kuva_ogris.json | rank-40 Kuva weapon | explicit `maxLevelCap: 40` |
| weapon_tenet_agendus.json | rank-40 Tenet weapon | second adversary family |
| weapon_coda_hema.json | rank-40 Coda weapon | third adversary family |
| exalted_artemis_bow.json | exalted weapon | `productCategory: SpecialItems` = exalted |
| sentinel_weapon_verglas.json | Companion weapon | `productCategory: SentinelWeapons` |
| part_zaw_grip.json | Zaw grip part | part mislabeled as `Pistols`; component-style name |
| part_kitgun_handle.json | Kitgun handle part | same mislabeling pattern |
| part_amp_prism.json | Amp prism part | same mislabeling pattern |
| part_kdrive_deck.json | K-Drive deck part | vehicle parts also labeled `Pistols` |

### Wiki module extracts

| Fixture | Module | Key | Notable fields |
|---|---|---|---|
| wiki_weapon_skana.json | Weapons/data/melee | Skana | MaxRank 30, Mastery 0, Class Sword |
| wiki_weapon_braton.json | Weapons/data/primary | Braton | MaxRank 30, Mastery 0, Class Rifle |
| wiki_weapon_kuva_ogris.json | Weapons/data/primary | Kuva Ogris | MaxRank 40, Mastery 15 |
| wiki_weapon_tenet_agendus.json | Weapons/data/melee | Tenet Agendus | MaxRank 40, Mastery 14 |
| wiki_weapon_coda_hema.json | Weapons/data/primary | Coda Hema | MaxRank 40, Mastery 17 |
| wiki_warframe_excalibur.json | Warframes/data | Excalibur | MaxRank 30, no Mastery field |
| wiki_archwing_odonata.json | Warframes/data | Odonata | MaxRank 30, no Mastery field |
| wiki_necramech_voidrig.json | Warframes/data | Voidrig | MaxRank 40, no Mastery field |
| wiki_companion_taxon.json | Companions/data | Taxon | Type Sentinel, no Mastery, no MaxRank |
| wiki_sentinel_weapon_verglas.json | Weapons/data/companion | Verglas | MaxRank 30, Mastery 0, Class Rifle, Slot Robotic |
| wiki_exalted_artemis_bow.json | Weapons/data/primary | Artemis Bow | MaxRank 30, Class "Exalted Weapon" |
| wiki_part_amp_prism.json | Weapons/data/modular | Cantic Prism | MaxRank 30, Mastery 0, Class Amp |

No Wiki extract exists for part_zaw_grip, part_kitgun_handle, and
part_kdrive_deck: those DE part IDs are not represented in any fetched module
(see quirks).

## Observed quirks (research notes)

### Public Export

1. Only the index file is LZMA-compressed; the manifests themselves are plain
   JSON despite their `.json!<hash>` cache-busting URLs.
2. Modular parts (Zaw, Kitgun, Amp, K-Drive) all carry
   `productCategory: "Pistols"` regardless of what they belong to. Category
   must be derived from the `uniqueName` path, never from `productCategory`,
   for modular records.
3. Assembled modular equipment does not exist as a DE record at all: only
   component parts are exported. The catalog identity for assembled Zaws,
   Kitguns, Amps, K-Drives, and MOA companions must come from the Wiki side or
   from reviewed overrides.
4. `ExportSentinels` records have no `masteryReq` field. Necramech records
   report `masteryReq: 0`, which contradicts known Wiki values. MR
   requirements for these families must be verified against the Wiki before
   use.
5. Archwing names embed an internal tag prefix (`<ARCHWING> Odonata`) that is
   not player-facing text.
6. `maxLevelCap` appears only on `ExportWeapons` (52 records, value 40:
   Kuva/Tenet/Coda). Its absence means the standard cap applies; 0 is never
   used explicitly for non-adversary weapons.
7. Exalted weapons live inside `ExportWeapons` with
   `productCategory: "SpecialItems"` and `/Lotus/Powersuits/...` uniqueNames;
   they must not be classified by path alone.
8. Weapon `name` values are title case ("Mara Detron"), contradicting the
   older Wiki documentation that claimed all caps.
9. Combat stats (damage types, crit, slam attacks, ...) dominate every weapon
   record but are irrelevant to Mastery tracking; the normalizer must ignore
   unknown fields rather than reject them.

### Warframe Wiki

10. The wiki's API is reduced relative to standard MediaWiki: content is not
    retrievable through `action=query&prop=revisions&rvprop=content` (the
    parameters are rejected). Use `action=parse&prop=wikitext` for module
    source and `prop=revisions&rvprop=ids|timestamp` only for revision
    metadata.
11. Module data is Lua source, not JSON. Table keys appear in three syntaxes:
    `["Name With Space"]`, `['Single Quoted']`, and bare `Name`. A parser must
    accept all three or it will silently drop entries.
12. Entry indentation depth differs per module and even per section inside one
    module (Warframes: sections at 1 tab, entries at 2; weapons: entries at 1;
    modular: Zaw heads at 1 tab, Amp prisms at 1 tab with single-quoted keys,
    nested variant tables deeper). The robust rule used for these extracts:
    the entry key is the nearest preceding table key whose indentation is
    exactly one tab less than the `InternalName` field's own indentation.
13. `InternalName` in Wiki entries matches DE `uniqueName` exactly for every
    non-modular item matched (12/15). It is the identity bridge between the
    two sources.
14. `Module:Vehicles/data` is nearly empty (2,335 characters): it has Kaithe
    and K-Drive sections but no K-Drive part data. The wiki does not model
    K-Drive parts, Kitgun handles, or Zaw grips in the fetched modules.
15. Weapon entries carry a `Mastery` field (MR requirement); Warframe,
    Archwing, Necramech, and Companion entries do not. DE export has the same
    gap, so MR for those families has no structured source in either feed.
16. No module exposes points-per-rank values. The full-catalog build did find a
    structured ignore flag, `_IgnoreInMasteryCount = true`, on entries that do
    not earn Mastery on their own (exalted weapons, beast claws, Railjack
    armaments, and the second "Atmosphere" entry of an Archgun). Gilding gates
    and "is mastery counted" decisions for whole families are reviewed
    constants with documented evidence in `catalog-overrides.json`, not parsed
    data.

## Resolved during the full-catalog build

The open questions below were answered when the full Public Export and Wiki
modules were retrieved through `tools/fetch_sources.py` and reviewed with
`tools/catalog_report.py`:

- Only the mastery component of a modular family counts: Zaw **strikes**,
  Kitgun **chambers**, Amp **prisms**, K-Drive **boards**, and the MOA/Hound
  **models**. Grips, links, loaders, scaffolds, braces, reactors, noses, jets,
  cores, gyros, brackets, bodies, legs, and tails are components.
- K-Drive boards award 200 points per rank without gilding; MOAs, Hounds,
  Predasites, and Vulpaphylas award 200 per rank and must be gilded.
- MR requirements for Warframes, Archwings, Necramechs, and Companions still
  have no structured source; they are reported as unknown rather than guessed.
- The Plexus is absent from both sources and is supplied by a reviewed override
  (`reviewed_items`). The Mandonel's Wiki entry had no `InternalName` until
  2026-12-27, so its maximum rank was a reviewed override until then
  (`unlinked_de_records`).

The earlier open questions are kept below as a record of the first research.

## Open questions from the first research

- points-per-rank values per family (100 vs 200) and the gilding credit gate:
  no structured source found; needs reviewed constants with evidence
- MR requirements for Warframes, Archwings, Necramechs, Companions: absent
  from both DE export and wiki modules (except weapons)
- stable identifiers for assembled modular items (Zaw/Kitgun/Amp/K-Drive):
  wiki module keys are candidate `wiki:<stable-key>` values, but coverage is
  partial (no Zaw grips, Kitgun handles, or K-Drive parts)
- Plexus (Railjack avionics grid) representation: not yet investigated
