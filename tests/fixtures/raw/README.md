# Raw Public Export fixtures

Small single-record slices of the Digital Extremes Public Export, retrieved on
2026-08-26 for the Phase 1 data-source spike. Each file is one record, stored
verbatim (pretty-printed UTF-8) exactly as it appears in the source manifest.
These files are the offline test input for the normalization pipeline.

## Source retrieval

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

## Record inventory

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

## Observed quirks (research notes)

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

## Open questions for the Wiki spike

- points-per-rank values per family (100 vs 200) and the gilding credit gate
- MR requirements missing/wrong in DE data (companions, Necramechs)
- whether assembled modular items have stable Wiki-side identifiers suitable
  for `wiki:<stable-key>` canonical IDs
- Plexus (Railjack avionics grid) representation, absent from these three
  manifests
