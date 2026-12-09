# A4 deposit layer handoff

Stage `02_deposits.py` at `pipeline/02_deposits.py` and `deposits.geojson` at
`app/public/data/deposits.geojson`. Keep the verifier and the two JSON audit
files here for release verification. The GeoJSON is 32,583 bytes and its
SHA-256 is `f02533bcade914de796880f25cb386e61919154409d8c25b4a9f2503f354a3b0`.

## Result and verification

- **36 onshore features from 47 source records.** The first-choice geometry
  for 20 features comes from the USGS Africa release. MRDS supplies the other
  16. Eleven additional records matched a kept feature within 2 km and are
  preserved under `also_in`. All kept and alternate positions are inside
  Ghana’s 10 km buffer in EPSG:32630. Every kept position is also inside the
  unbuffered boundary.
- **All 28 unique source URLs passed GET and content checks.** The 27 distinct
  MRDS detail links returned their expected record headings. The USGS Africa
  DOI resolved to the ScienceBase release with the expected FileGDB. Every
  Africa feature retains its published database ID and upstream USGS
  reference. `verification-evidence.json` records the URL results and
  feature-file SHA-256. `build-evidence.json` records excluded IDs and the
  distance to the kept site for each duplicate.
- **Coverage decisions.** Thirteen records carry a historical MRDS Producer
  tag as a primary or alternate source observation. It does not establish
  current status. The published layer contains 28 occurrences and eight
  historical prospects labeled `exploration`. The source releases do
  not quantify horizontal accuracy for the retained records. All 36
  `position_accuracy_m` values are null, and a note explains the reason on
  each feature. Regional fallbacks, documented town and country proxies,
  unrelated exact coordinate collisions, plants, unnamed sites, and records
  without a supported primary commodity were filtered.
- **Rights and lineage.** MRDS is U.S. public domain. The Africa release is
  CC0. Its published deposits layer identifies the upstream USGS references,
  which the build carries per record. The facilities layer includes
  coordinates explicitly sourced from Google Earth. The 77 Ghana rows of
  the exploration layer cite an unpublished USGS compilation without
  per-point coordinate lineage, while the release metadata describes
  validation against Google Earth or Esri imagery for some features. Those
  rows are held pending eligible point provenance. The two release inputs
  contribute the map data. The geoBoundaries ADM0 input contributes the
  eligibility boundary.
  [USGS MRDS](https://mrdata.usgs.gov/mrds/) ·
  [USGS Africa data release](https://doi.org/10.5066/P97EQWXP) ·
  [Layer metadata XML](https://www.sciencebase.gov/catalog/file/get/607611a9d34e018b3201cbbf?f=__disk__97%2Fa8%2F1c%2F97a81ce9e362ed344226f8ca36776ec58c10ff45)

## Frontend and packaging

- Use `commodity_group` for the mockup palette and `commodity` for the
  deposit label. `commodities` holds the available normalized commodity
  list. The release uses `gold`, `bauxite`, `ferrous` and `critical`.
- Style `position_accuracy_m: null` as a soft, fixed-size screen symbol.
  Show “Position accuracy unreported” in the details. Only a sourced
  numeric accuracy can label a map symbol as a measured uncertainty radius.
  The independent 10–200 km distance ring still works from the approximate
  source point.
- Use the value of `coverage.offshore_note` as visible coverage copy.
  Display `source_record_id` next to the source link and mark an
  `exploration` record as a historical prospect. `host_geology` is nullable.
  The broad USGS Africa `deposit_type` is a separate field.
- Manifest source IDs are `usgs-mrds`, `usgs-africa-minerals` and
  `ghana-adm0` for the eligibility boundary. The layer is a GeoJSON file.

## Offshore investigation

- **Jubilee.** The ResourceContracts PDF stops at the signature pages. The
  Ghana Petroleum Commission copy includes Exhibit B’s 32 unit-area vertices
  and WGS 84 UTM zone 30 coordinates. An offline containment probe built a
  valid polygon from the published UTM column. The GEM project marker falls
  about 1.44 km inside the 2009 unit boundary. GEM cites Climate TRACE’s
  fossil fuel operations emissions asset inventory for that marker. The
  chain from the asset marker back to an eligible measured geological field
  position remains unresolved. The Commission exhibit is also still a held
  source, and its applicable current unit geometry has yet to be pinned.
  [ResourceContracts PDF](https://resourcecontracts-nrgi.s3-us-west-2.amazonaws.com/138/138-ghana-unitization-and-unit-operating-agreement-jubilee-field-unit.pdf) ·
  [Commission Exhibit B](https://www.petrocom.gov.gh/L%26C_folder/Pet_register/jubilee/Part%201.pdf#page=120) ·
  [GEM coordinate citation](https://www.gem.wiki/w/index.php?title=Jubilee_Oil_and_Gas_Project_(Ghana)&oldid=1163368)
- **TEN.** The Petroleum Commission scan contains the original 2006 Deepwater
  Tano contract area. Its coordinate table gives latitude and longitude
  without an explicit datum. The December 2025 amendment extends the agreement.
  An eligible coordinate and the applicable current block footprint for the
  TEN developments are still unresolved.
  [Deepwater Tano Annex 1](https://www.petrocom.gov.gh/L%26C_folder/Pet_register/jubilee/DEEPWATER%20TANO/A.%20DEEPWATER%20TANO%20PETROLEUM%20AGREEMENT.pdf#page=93) ·
  [2025 amendment](https://www.sec.gov/Archives/edgar/data/1509991/000150999126000027/ex104dwtpaamendment_execut.htm)
- **Sankofa and Gye Nyame.** The GEM Sankofa point also cites the emissions
  asset inventory. The Petroleum Commission Cape Three Points Block 4
  annex identifies separate OCTP gas development areas for Sankofa Main/East
  and Gye Nyame, but the scanned table could not be verified from the
  available text. Neither the point origin nor WGS 84 block containment
  was established.
  [GEM Sankofa coordinate citation](https://www.gem.wiki/w/index.php?title=Sankofa_Gas_Field_(Ghana)&oldid=1166074) ·
  [Commission OCTP annex](https://www.petrocom.gov.gh/L%26C_folder/Pet_register/cape_three_points_block_4/A.pdf#page=105)

No offshore geometry enters the release. This implements the owner’s
pending-coverage decision in `TASKS.md`.

## Reproduce

Run from the repository root with Python 3.11, PyYAML 6.0.2, Shapely 2.2.0,
pyogrio 0.13.0 and pyproj 3.7.2. The builder verifies each input's exact
size and digest against the catalogue, uses the catalogue retrieval date
where supplied, and requires the recorded UTC acquisition date for a
provider-metadata pin with no retrieval date.

```powershell
python pipeline/A4/02_deposits.py --acquired 2026-12-09 --output pipeline/A4/deposits.geojson --report pipeline/A4/build-evidence.json
python pipeline/A4/verify_deposits.py pipeline/A4/deposits.geojson pipeline/raw/ghana-adm0/geoBoundaries-GHA-ADM0.geojson pipeline/A4/build-evidence.json --check-links --output pipeline/A4/verification-evidence.json
```

Without `--check-links`, the verifier runs offline. A repeat build produced
byte-for-byte identical GeoJSON and filtering evidence. Deduplication checks
covered the 2 km boundary, the tighter stated accuracy, an unknown accuracy
losing to a stated one, and exact-name precedence over an alias.
