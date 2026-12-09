# Ghana Resource Atlas progress for Claude

Snapshot taken December 8, 2026 at 7:57 PM America/Chicago (December 9 at 01:57 UTC).
Workspace is `C:\Users\lyk.oda\Desktop\ghana overlay`. The atlas is unfinished.

Continuation update on December 8 at 8:04 PM America/Chicago. The owner asked Codex
to continue implementation. The corrected SOC raster is complete, with 3,640,264
valid dry-land statistics samples. Eight suitability regression tests passed when
run by the orchestrator. Settlement-distance preparation is still active. A5's
`pipeline/A5/.work/run_release.py` waits for preparation checkpoints, combines them,
then launches production scoring. Check these processes before starting duplicate
jobs. The source correction is now committed locally as `b062d4d`.

Subsequent update. Combined preparation finished at 8:04 PM America/Chicago and
production scoring started. `prepared.json` matches the canonical catalogue and
configuration hashes. `pipeline/03_suitability.py` has been updated to the current
staged entry point and its canonical CLI check passed. A6 remains queued until the
production suitability outputs and required checks are available.

## Read first

Read `AGENTS.md` and `design/mockup-atlas.html` in full, then `TASKS.md`.
AGENTS.md defines the ten specialist contracts, execution graph and eleven acceptance
tests. The orchestrator owns integration and the task log and delegates feature code.
Agents work in separate directories and exchange outcomes through files. A10 runs
last, alone, with only the repository and specification, and writes `VERIFICATION.md`.

## Approved decisions

- Vite with TypeScript, MapLibre GL JS pinned to 5.24.1, and PMTiles. The rationale
  is in README.md. Keep this stack decision.
- Static output, Vercel Hobby, private personal use, manual offline processing.
  The deployment budget is under 90 MB. Every source needs visible attribution.
- Use OSM protected-area and national-park polygons in place of WDPA and disclose
  the coverage difference. The owner explicitly approved this replacement.
- Release verified layers with offshore coverage visibly pending when eligible
  coordinates and licensed-block containment cannot be established.
- The owner approved the full rules in `pipeline/A5/SCORING-PROPOSAL.md`, including
  pH and rainfall taper endpoints, SOC percentiles and missing-input handling.
- Use surveyed Leklata at about 900 m for the mountain checkpoint, keeping the
  ±25 m tolerance and recording the original Afadja mismatch.
- Buildable and farmable overlays may overlap each other. Both exclude the hard
  mask. Count their union once. Record wider Volta floodplain mismatches.
- Use UTM 30N offline and great-circle distance for interactive measurement.
- No Vercel project was specified. The owner answered “dunno” when asked. The
  proposed project name is `ghana-resource-atlas`. Deployment authentication and
  project selection are still pending.

## Completed and verified

| Work | Evidence and result |
|---|---|
| Source catalogue and acquisition | `pipeline/sources.yaml`, `pipeline/00_fetch.py`, `pipeline/raw/`. All 361 selected files passed the canonical checksum verifier, totaling 2,955,043,413 bytes. |
| Attribution catalogue | `app/src/data/attribution.json` contains the selected source credits. UI rendering remains pending. |
| Terrain surfaces | `pipeline/derived/dem_utm.tif`, `slope_deg.tif`, `aspect.tif`, `hillshade.tif`. Aligned 30 m EPSG:32630 grid, Ghana plus 10 km buffer. All masks matched, and 424,800 source cells matched along 59 tile edges. |
| Elevation checkpoints | Leklata 903.913 m, Accra 60.471 m, Kumasi 269.889 m, Tamale 195.836 m, Lake Volta 79.500 m. All passed. Original Afadja was 575.040 m against 885 m. |
| Raster archives | `pipeline/tiles/terrain-rgb.pmtiles` is 116,328,258 bytes. `hillshade.pmtiles` is 55,573,771 bytes. All 3,711 tiles per archive passed decode and coverage checks across z0–12. The canonical verifier passed after promotion. |
| Deposits | `app/public/data/deposits.geojson` contains 36 onshore features from 47 records. All are contained, all 28 distinct source URLs passed live HTTPS and content checks, and the canonical rebuild matched the staged SHA-256. |

Terrain evidence is in `pipeline/A3/surfaces-verification.json`,
`tiles-verification.json` and `HANDOFF.md`. Deposit evidence is in
`pipeline/A4/verification-evidence.json`, `build-evidence.json` and `HANDOFF.md`.
All retained deposit accuracies are unreported (`position_accuracy_m: null`).
Render soft symbols and state that accuracy is unreported. Historical source status
does not establish current production. Offshore geometry is absent under the approval.

## Active A5 work

A5 is still running. Check current processes and its handoff before starting another
run against the same output directory. Settlement-distance preparation and the
corrected SOC preparation were active at this snapshot.

The first source catalogue omitted 16 required SOC tiles per depth because pH and
SOC use different native tile tessellations. A5 staged 48 additions in
`pipeline/A5/soil-source-additions.json`. The orchestrator promoted all 17,642,300
bytes and their pins, then verified the full 361-file catalogue. That promotion is
complete. `pipeline/A1/sources.yaml` is the original handoff snapshot. The canonical
`pipeline/sources.yaml` contains the correction.

The corrected SOC stage is rebuilding. Existing pH, land-cover, surface-water and
rainfall stages are reused. A5 reports seven synthetic tests passing, including
missing-source rejection and selective stage invalidation. The orchestrator ran the
earlier five-test suite successfully. Re-run the updated suite before final handoff.

All active scratch and outputs are under `pipeline/A5/.work/model/`. Road-distance
processing finished. The final national score rasters and suitability polygons have
yet to pass release checks. The staged `pipeline/A5/03_suitability.py` has changed
since its preliminary promotion to `pipeline/03_suitability.py`. Promote the final
entry point and config again after A5 finishes. Its implementation modules stay in A5.

Initial hard-mask checks found 39.55% constrained in the Atewa sample, 14.85% in
Akwapim–Togo and 32.61% in Lower Volta. These conflict with the broad spot-check
expectations. Confirm the full production result and seek owner disposition for
remaining failures. Preserve the approved rules. The first incomplete SOC result
must be superseded before assessing national coverage.

## Remaining execution order

1. Finish A5 preparation, scoring, sieve and polygonization. Check model coverage,
   constrained overlap, area tolerance, sample locations and final source lineage.
2. Start A6 packaging after A3–A5 outputs clear their gates. A6 publishes the manifest
   contract. A8 can then start design against that contract while packaging finishes.
3. Run A7 frontend, integrate A8 design and reproduce the approved mockup on real data.
4. Run A9 deployment and manual-only pipeline workflow. Verify protected access,
   cold performance, ranges, source attribution and all network requests.
5. Run A10 alone and resolve or obtain explicit waivers for every failure.

No application shell, final manifest, deployment or A10 verification exists yet.

## Hosting and environment findings

README.md links the verified Hobby limits. The CLI upload limit is 100 MB, retained
team deployment storage is 10 GB and monthly Fast Data Transfer is 100 GB. Terrain-RGB
needs an external origin under the 90 MB budget. A9 must verify actual deployed 206
responses and anonymous denial. Current Vercel docs describe environment-backed
request-header transforms in `vercel.json`. A fixed GET/HEAD rewrite to private Blob
is a candidate that still needs live validation. See the source links in TASKS.md.

GitHub CLI is authenticated as `N1t-source`, but there is no Git remote. Vercel CLI
and linked-project state were absent. No external publication has occurred.

Python 3.11 is available as `python`. A3 dependencies are in `pipeline/A3/.deps`,
A4 in `pipeline/A4/.deps`, and A5 in `pipeline/A5/.packages`. The inherited PROJ
environment points at PostgreSQL's incompatible database. Clear `PROJ_LIB` and
`PROJ_DATA` for the pipeline commands, as the agent handoffs describe. Packages
already have bundled projection databases. Network operations may require the
normal sandbox escalation route. Git writes also required escalation.

Raw files, rasters, tile archives, dependencies and scratch are ignored by Git.
Canonical terrain rasters are hard links to completed A3 staged rasters. Canonical
archives are checked copies. `.gitattributes` preserves published data and catalogue
bytes across checkouts.

Local commits are `f04c9e6` for specification, sources and deposits, and `b7ff83f`
for terrain and verification. The SOC correction, A5 work and latest documentation
remain uncommitted at this snapshot. Inspect `git status` before integration.

## Useful commands

Run from the repository root with the corresponding dependencies available.

```powershell
python pipeline/00_fetch.py --verify-only
python pipeline/verify_terrain.py --stage tiles
python pipeline/A4/verify_deposits.py app/public/data/deposits.geojson pipeline/raw/ghana-adm0/geoBoundaries-GHA-ADM0.geojson pipeline/A4/build-evidence.json --check-links
python -B pipeline/A5/test_suitability.py -v
```

For A5, inspect its current handoff and running processes first. Its entry point
supports `prepare`, `score`, and selective `--prepare-only osm` or `natural` stages.
Finish combined preparation to write `prepared.json` before scoring. Resume existing
checkpoints after validating their input fingerprints.
