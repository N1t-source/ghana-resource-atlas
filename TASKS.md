# Task log

The orchestrator owns this log. Each specialist stages work in its own directory under
`pipeline/` or `app/` and hands off through repository files and this log. The orchestrator
promotes artefacts and marks a task done only after its artefact exists and its check passes.

| ID | Owner | Task | Needs | State | Artefact | Check |
|----|-------|------|-------|-------|----------|-------|
| 0.1 | Orchestrator | Read brief and mockup, confirm stack | — | done | `README.md` | Vite rationale and MapLibre pin recorded |
| 1.1 | A1 | Verify licences and pin inputs and checksums | 0.1 | done | `pipeline/sources.yaml` | 361 selected pins passed catalogue checks, including the corrected SOC coverage. Pending offshore coverage is documented |
| 1.2 | A1 | Prepare UI attribution | 1.1 | done | `app/src/data/attribution.json` | All 11 selected source IDs have a credit and licence link |
| 2.1 | A2 | Implement and run resumable acquisition | A1 selected pins | done | `pipeline/00_fetch.py`, `pipeline/raw/` | Resume and tamper checks passed. Independent verification matched all 361 pins and 2,955,043,413 bytes |
| 3.1 | A3 | Mosaic, void-fill, project and clip DEM | 2.1 | done | `pipeline/derived/dem_utm.tif` | Projected DEM reopened on the 30 m UTM 30N grid. All five approved elevation samples passed within ±25 m |
| 3.2 | A3 | Derive slope, aspect and hillshade | 3.1 | done | `pipeline/derived/`, `pipeline/A3/surfaces-verification.json` | 293,158,808 valid cells per raster. All four masks matched the buffered boundary, the 45° plane test passed, and 424,800 source cells matched along 59 tile edges |
| 3.3 | A3 | Build terrain and shaded relief tiles | 3.2 | done | `pipeline/tiles/`, `pipeline/01_terrain.py` | Canonical verifier decoded all 3,711 tiles per archive across z0–12, checked clipped relief alpha and matched staged SHA-256 values. Terrain-RGB is 116,328,258 bytes and requires external storage |
| 4.1 | A4 | Build deposits from eligible records | 2.1 | done | `pipeline/02_deposits.py`, `app/public/data/deposits.geojson` | Canonical rebuild matched verified SHA-256. All 36 features and 47 source records passed schema and containment checks. All 28 distinct source URLs passed live GET and content checks |
| 5.1 | A5 | Propose scoring rules and prepare non-slope inputs | 2.1 | done | `pipeline/suitability.yaml`, `pipeline/A5/.work/model/prepared.json` | Approved configuration and corrected catalogue fingerprints recorded. All preparation checkpoints completed. Eight regression tests passed |
| 5.2 | A5 | Generate and test independent suitability overlays | 3.2, 5.1 | in progress | `pipeline/derived/`, `app/public/data/suitability.geojson` or PMTiles | Production scoring started. Validate constrained overlap, unique classified area within 2% and named spot checks |
| 6.1 | A6 | Publish placeholder manifest contract | 3.3, 4.1, 5.2 | queued | `app/public/data/manifest.json` | Validated layer IDs, source IDs, formats, byte counts and build dates |
| 6.2 | A6 | Package final web data | 6.1 | queued | `pipeline/04_package.py`, `app/public/` | Files match manifest, static build under 90 MB, external archives verifiable |
| 7.1 | A7 | Build MapLibre shell and layer controls | 6.2 | queued | `app/src/` | Static build, shell paint before tiles, layer order and keyboard access |
| 7.2 | A7 | Add inspection, opacity, measurement and permalink | 7.1 | queued | `app/src/` | Interaction checks and state round-trip pass, uncertainty shown |
| 8.1 | A8 | Build approved design and responsive controls | 6.1 | queued | `app/src/styles/` | Theme contrast, deuteranopia, 360 px controls, above-fold attribution |
| 9.1 | A9 | Configure and verify protected static deployment | 6.2, 7.2, 8.1 | queued | `vercel.json`, `README.md` | Cold authenticated load and 206 ranges, anonymous denial, no CORS errors or 404s |
| 9.2 | A9 | Configure manual pipeline workflow | 7.2, 8.1 | queued | `.github/workflows/` | Only manual dispatch triggers the documented offline pipeline |
| 10.1 | A10 | Independently re-run AGENTS.md §7 | A1–A9 | queued | `VERIFICATION.md` | Eleven results recorded, licence audit and stress cases complete |
| 0.2 | Orchestrator | Run release acceptance and integrate final result | 10.1 | queued | `TASKS.md` | Every check has passed or has a written owner waiver |

## Accepted decisions

- Draw relief, water, suitability and deposits in that order from bottom to top.
- Allow buildable and farmable to overlap. Apply the written constrained mask to both,
  count the classified union once, and report any wider Volta floodplain mismatch.
- The owner approved replacing the WDPA protected-area input with eligible OpenStreetMap
  protected-area and national-park polygons. Disclose the coverage difference in the UI
  and preserve OSM attribution. Keep the other hard-mask rules as written.
- The owner approved releasing verified layers with offshore coverage visibly marked
  pending if no offshore field passes both provenance and licensed-block containment.
  Do not use mockup coordinates or show a marker from an unverified source.
- Use UTM 30N offline and great-circle distances for interactive tools.
- The owner approved the full `pipeline/A5/SCORING-PROPOSAL.md` and matching
  configuration. A5 may run production scoring once A3's aligned slope passes its
  handoff checks.
- The owner approved substituting surveyed Leklata (about 900 m EGM2008) for the
  disputed Afadja (885 m) benchmark in A3 and acceptance test 3, with the original
  ±25 m tolerance. Record the original Afadja comparison alongside the new result.
  [Leklata field measurements](https://www.countryhighpoints.com/highpoints-of-ghana-togo-benin/)

## Work notes

- A5 found incomplete SOC tile coverage in the source catalogue. Publisher VRTs use
  different tile tessellations for pH and SOC. A5 may stage corrected SoilGrids pins
  and acquisition evidence in its own directory. The orchestrator will validate and
  promote the catalogue correction, then run the canonical acquisition verifier.
  Keep the approved model and NoData rules. Production scoring resumes after the
  corrected source coverage and checksums pass.
- The 48 missing SOC files are now in `pipeline/raw/isric-soilgrids/` and their
  pins are in `pipeline/sources.yaml`. The orchestrator independently matched
  their SHA-256 values and 17,642,300 total bytes. Full acquisition verification
  passed against all 361 selected files. A5 should rebuild the soil stage
  with the corrected catalogue and preserve the approval already recorded.

- The four completed terrain rasters are available at their canonical paths in
  `pipeline/derived/`. The production DEM measured 903.9 m at Leklata, 60.5 m at
  Accra, 269.9 m at Kumasi, 195.8 m at Tamale and 79.5 m at Lake Volta. The
  original Afadja point measured 575.0 m. A3's handoff documents the boundary
  discrepancy at Leklata and specifies when A5 may use the final slope.
- No existing Vercel project was specified. Use `ghana-resource-atlas` as the
  proposed name in the owner's Hobby workspace. Confirm protection before upload.
- For external PMTiles, test the object origin separately from Vercel's page
  protection. Cloudflare documents R2 with Access on a custom domain and the
  public `r2.dev` endpoint disabled. Vercel Blob supports time-limited object
  URLs. A manifest with an expiring URL needs a documented renewal path. Keep
  account and write tokens out of browser assets. [R2 access controls](https://developers.cloudflare.com/r2/buckets/public-buckets/#access-control)
  · [Vercel Blob signed URLs](https://vercel.com/changelog/signed-urls-are-now-available-for-vercel-blob)
- A9 should evaluate a fixed GET/HEAD CDN rewrite to private Vercel Blob. Current
  `vercel.json` route transforms support environment expansion for an upstream
  Authorization header, which could keep the origin private through the protected
  deployment without a Function. Restrict routes to named archive paths and read
  methods, preserve Range, and verify 206 plus anonymous denial at both origins.
  This is a candidate pending live validation. [Vercel route environment variables](https://vercel.com/docs/project-configuration/vercel-json#using-environment-variables-in-routes)

- Default shell DNS was unavailable for public data and package hosts. A scoped
  escalated HEAD request to the official Copernicus DEM inventory returned HTTP 200.
  Use the standard escalation route for public source checks or acquisition when
  default shell access fails. Direct network access is needed to verify download bytes.
- The ResourceContracts API lists a direct [Jubilee contract PDF](https://resourcecontracts-nrgi.s3-us-west-2.amazonaws.com/138/138-ghana-unitization-and-unit-operating-agreement-jubilee-field-unit.pdf)
  if the website download endpoint fails. The agreement refers to Exhibit B for the
  unit coordinates. Check that the exhibit and datum are present before relying on it.
- The first A1 handoff pins 312 eligible files from 10 sources. A2 can acquire this
  verified set while A1 closes the remaining source gaps. Acquisition does not clear
  offshore features for production.
- The final A1 handoff adds `ghana-adm1` from HDX, including all 16 regions. The revised
  catalogue and attribution are at their canonical paths. A2 must add that source to
  its first run and verify all 313 files against the revised catalogue.
- A6 should check the basemap builder's inputs before enabling automatic downloads.
  AGENTS.md also allows a dated official Protomaps build. An offline Ghana extract
  can be hosted with the atlas after recording its source version, derived checksum,
  and data credits. [Build instructions](https://docs.protomaps.com/basemaps/build) ·
  [Dated builds](https://docs.protomaps.com/basemaps/downloads) ·
  [Input licences](https://github.com/protomaps/basemaps/blob/main/LICENSE_DATA.md)
- Verify each pipeline entry point from its final `pipeline/` path before handoff.
  Defaults must still locate `sources.yaml`, raw files and the correct helper modules.
  Use ignored locations for work files. The scoring approval and terrain handoff are
  orchestration gates for this release. The reusable pipeline should validate input
  files and grid alignment without parsing the wording of Markdown handoff notes.
