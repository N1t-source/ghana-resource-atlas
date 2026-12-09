# AGENTS.md — Ghana Terrain & Resource Atlas

Brief for Codex. Read this file top to bottom before writing any code. It defines the
product, the hard constraints, the agent roster, the contracts between agents, and the
acceptance tests. Where this file and your own judgement disagree, follow this file or
stop and ask.

This file lives at the root of the Ghana Resource Atlas repository. Everything the
project needs is in this tree; nothing lives in a chat session.

---

## 0. One-paragraph summary

Build a private, static web map of Ghana. It shows shaded relief derived from public
elevation data, clipped to the national border; water; a layer of known mineral and
hydrocarbon occurrences from public databases; and a derived land-suitability layer that
classifies the country into polygons scored for building, farming, or constrained. It is
hosted on Vercel as static files. No server runs anywhere, ever. It is for one person's
own study, not for sale, not for public release.

---

## 1. Hard constraints — do not negotiate these

1. **Static only.** The deployed artefact is HTML, CSS, JS, and pre-computed data files.
   No Node server at request time, no database, no cron, no API routes that do work. If a
   feature cannot be done with pre-baked data plus client-side JS, it is cut or it moves
   into the offline pipeline.
2. **Nothing runs on the owner's machine in production.** The owner does not want a
   local host up 24/7. Heavy geoprocessing runs *once*, offline or in CI; its outputs are
   committed or uploaded, and the website only reads them.
3. **Vercel Hobby tier.** Assume the free tier. Respect its limits, and state them in the
   README once you have verified the current numbers: per-file size, total deployment
   size, and bandwidth. If a data file would blow the limit, move it to object storage
   (Vercel Blob or Cloudflare R2) and fetch by HTTP range; do not silently ship a 400 MB
   file.
4. **Private, personal, non-commercial.** No analytics, no third-party trackers, no ads,
   no sign-up, no collection of anyone's data. Keep the repo private.
5. **Licence-clean.** Every data source must be public domain or openly licensed for this
   use, with attribution rendered in the UI. Do not use Google Maps or Google Earth tiles,
   imagery, or geocoding output in the deployed app — their terms do not fit this. Google
   Earth is fine as a thing the owner looks at while working; it is not a data source here.
6. **Honest labelling.** Derived suitability is a model, not ground truth. Every derived
   layer carries its inputs, its weights, and its date in the UI. Never present a modelled
   polygon as a survey or as legal advice about land.

---

## 1b. Start from the mockup

`design/mockup-atlas.html` is a working visual reference, already approved. It is a
single hand-written HTML page with fake geometry and sample deposits. It is **not** the
application and none of its SVG goes into production, but it is the agreed answer to
"what should this look like and what can you do on it". Treat it as the spec for:

- the layer set and the order they stack in (relief, water, suitability, deposits)
- the three-way suitability split and its hatch-over-colour treatment
- the commodity colour categories
- the selection panel, the distance ring, and the sources panel
- the overall plate-plus-control-column layout and its phone behaviour

A7 and A8 reproduce that experience on real data in MapLibre. If an agent wants to depart
from it, say why in `TASKS.md` first.

---

## 2. What is already decided

- **Frontend:** MapLibre GL JS (v5.x, pinned exactly). No Mapbox GL, licence reasons.
- **Framework:** Next.js with `output: 'export'`, or plain Vite + TypeScript. Prefer Vite
  unless you need routing; the simpler build wins. Decide once, record the reason in the
  README, do not revisit.
- **Tiles:** PMTiles (single-file archive, HTTP range requests) via `pmtiles` + the
  MapLibre protocol. This is what makes a serverless tile stack possible.
- **Basemap:** Protomaps basemap built from an OpenStreetMap extract of Ghana (Geofabrik),
  or the Protomaps hosted build. Minimal style: no POIs, no clutter; this is a terrain map.
- **Terrain:** Terrain-RGB raster tiles from a DEM, used both for hillshade and for
  MapLibre's `terrain` source if 3D is enabled.
- **Projection:** Web Mercator for display; EPSG:32630 (UTM 30N) for every area, distance,
  and slope computation. Never compute area in degrees.
- **Language:** TypeScript for the app, Python for the pipeline.

---

## 3. Agent roster

Run as an orchestrator plus specialist subagents. Each subagent gets its own context, its
own working directory under `pipeline/` or `app/`, and a written contract below. Agents
communicate **only** through files on disk and through the orchestrator's task log. No
agent edits another agent's directory.

### Orchestrator
- Owns `AGENTS.md`, `README.md`, `TASKS.md`, and the final merge.
- Decomposes work, fans out, collects, and runs the acceptance tests in §7.
- Keeps a running `TASKS.md` with one line per task: id, owner agent, state, artefact path.
- Never writes feature code itself.
- Enforces: no agent may mark a task done without its artefact existing on disk and its
  test passing.

### A1 — Source & Licence agent
- Finds and records every data source: URL, licence, version, retrieval date, checksum.
- Writes `pipeline/sources.yaml` and `app/src/data/attribution.json`.
- Baseline sources to verify and pin (check each one's current URL and terms yourself):
  - Elevation: NASA SRTM 1-arcsecond (SRTMGL1 v003) or Copernicus DEM GLO-30.
  - Border and admin: GADM level 0–2, or Ghana Statistical Service shapefiles.
  - Land cover: ESA WorldCover 10 m.
  - Soil: ISRIC SoilGrids 250 m (pH, clay, SOC, depth to bedrock).
  - Rainfall: CHIRPS, long-term annual mean.
  - Protected areas: WDPA (check the redistribution clause — it is stricter than most).
  - Surface water and flood: JRC Global Surface Water.
  - Roads, settlements, rivers: OpenStreetMap via Geofabrik Ghana extract.
  - Mineral occurrences: USGS Mineral Resources Data System, USGS Africa mineral
    deposits database, Ghana Geological Survey Authority publications.
  - Oil and gas: Petroleum Commission Ghana block maps.
- **Deliverable gate:** if a source's licence forbids redistribution, say so loudly and
  propose a fallback *before* anyone builds on it.

### A2 — Acquisition agent
- Downloads everything A1 pinned into `pipeline/raw/`, one subdirectory per source.
- Writes `pipeline/00_fetch.py`, idempotent, resumable, checksum-verified.
- Raw data is **never** committed. `.gitignore` it. Record sizes in `sources.yaml`.

### A3 — Terrain agent
- Mosaics the DEM, reprojects to UTM 30N, clips to the Ghana border with a 10 km buffer.
- Produces, in `pipeline/derived/`:
  - `dem_utm.tif` (void-filled, 30 m)
  - `slope_deg.tif`
  - `aspect.tif`
  - `hillshade.tif` (multi-azimuth looks better than the default 315°)
- Then Terrain-RGB tiles z0–z12 and a hillshade PMTiles archive in `pipeline/tiles/`.
- Tools: GDAL, `rio-rgbify`, `rio-mbtiles`, `pmtiles convert`.
- **Test:** sampled elevation at five known points (Mount Afadja ~885 m, Accra ~60 m,
  Kumasi ~250 m, Tamale ~180 m, Lake Volta surface ~85 m) is within ±25 m.

### A4 — Deposits agent
- Builds `app/public/data/deposits.geojson` from the mineral sources.
- Schema per feature: `id`, `name`, `commodity` (controlled vocabulary), `status`
  (producing / past / exploration / occurrence), `host_geology`, `lat`, `lon`,
  `position_accuracy_m`, `source_id`, `source_url`, `retrieved`.
- Deduplicate across databases by name and 2 km proximity; keep the record with the
  tighter stated accuracy and list the others under `also_in`.
- **Be precise about precision.** Where a source gives a surveyed coordinate, keep it.
  Where it gives a district centroid or a digitised point from a scanned map, set
  `position_accuracy_m` honestly (often 1000–5000 m) and let the UI draw it as a soft
  circle rather than a pin. Never upgrade a vague location into a sharp one.
- **Test:** every feature has a resolvable `source_url`; no feature falls outside the
  Ghana border buffer except the offshore oil fields, which must fall inside their block.

### A5 — Suitability agent
- The core derived product. Weighted raster overlay on a 30 m grid in UTM 30N, then
  polygonised.
- Inputs and default scoring (all configurable in `pipeline/suitability.yaml`):

  **Buildable**
  | Factor | Rule | Weight |
  |---|---|---|
  | Slope | <5° = 1.0, 5–8° = 0.7, 8–15° = 0.3, >15° = 0 | 0.30 |
  | Land cover | bare/grass/cropland = 1.0, shrub = 0.7, tree cover = 0.3, wetland/water = 0 | 0.20 |
  | Distance to road | <1 km = 1.0, falling to 0 at 10 km | 0.20 |
  | Flood exposure | JRC permanent/seasonal water = 0, within 500 m = 0.3 | 0.15 |
  | Distance to settlement | <5 km = 1.0, falling to 0 at 30 km | 0.15 |

  **Farmable**
  | Factor | Rule | Weight |
  |---|---|---|
  | Slope | <8° = 1.0, 8–15° = 0.6, 15–25° = 0.2, >25° = 0 | 0.20 |
  | Soil pH | 5.5–7.0 = 1.0, tapering outward | 0.20 |
  | Soil organic carbon | higher is better, normalised | 0.15 |
  | Annual rainfall | 1000–1600 mm = 1.0, tapering | 0.25 |
  | Land cover | cropland/grass = 1.0, shrub = 0.8, tree cover = 0.4, built = 0 | 0.20 |

  **Constrained** — a hard mask, not a score. Any cell inside a WDPA protected area, a
  JRC permanent water body, slope >25°, or a 100 m river buffer is constrained and is
  excluded from the other two layers regardless of their scores.

- Outputs: `suitability_build.tif`, `suitability_farm.tif`, `constrained.tif`, then
  classed into three bands (high ≥0.7, moderate 0.5–0.7, low <0.5), sieved to remove
  specks under 5 ha, polygonised, simplified with Douglas-Peucker at 50 m, and written as
  `app/public/data/suitability.geojson` (or PMTiles if over 5 MB).
- Each polygon carries `class`, `score_mean`, `area_ha`, and `limiting_factor` — the
  input that scored lowest, which is what makes the layer actually useful to read.
- **Test:** no suitability polygon overlaps a constrained polygon. Total classified area
  is within 2% of Ghana's land area (~227,500 km²). Spot-check: the Accra plains come out
  mostly buildable; the Atewa and Akwapim-Togo ranges come out constrained; the Volta
  floodplain comes out constrained; the northern savanna comes out farmable.

### A6 — Packaging agent
- Turns everything into web-ready assets under `app/public/`:
  - PMTiles archives for basemap, hillshade, terrain-RGB.
  - GeoJSON for anything under ~5 MB; PMTiles for anything larger.
  - A `manifest.json` listing every layer, its file, its size, its source ids, and its
    build date.
- Enforces the size budget: **total deployment under 90 MB**, no single file over the
  Vercel per-file limit. If a budget is breached, the agent moves that file to object
  storage, records the URL in `manifest.json`, and verifies range requests work from the
  deployed origin.

### A7 — Map frontend agent
- Builds the MapLibre app: layer registry, style JSON, sources from `manifest.json`.
- Features, in priority order:
  1. Hillshade + basemap, border clip, scale bar, north arrow.
  2. Layer switches, grouped: terrain / water / deposits / suitability.
  3. Deposit markers sized or softened by `position_accuracy_m`, click for a detail panel.
  4. Suitability polygons with a legend, opacity slider, and a `limiting_factor` readout
     on hover.
  5. A measure tool: click two points for a great-circle distance; a radius ring around
     any selected deposit, 10–200 km.
  6. A permalink that encodes centre, zoom, active layers, and selection in the URL hash.
- State in the URL hash and in `localStorage`, wrapped in try/catch. No backend state.
- **Test:** Lighthouse performance ≥85 on a throttled 4G profile; first meaningful paint
  before the tiles finish; no console errors; keyboard reachable controls.

### A8 — Design agent
- Owns typography, palette, dark mode, and the legend. One token block, every colour
  defined once in light and redefined for dark; the map style swaps with the theme.
- Cartographic discipline: sequential ramp for elevation, categorical for commodity,
  diverging never. Hatch or texture for suitability so it does not fight the commodity
  colours. Colour-blind safe; verify with a deuteranopia simulation.
- Mobile layout down to 360 px: panel becomes a bottom sheet, map keeps full width.

### A9 — Deployment agent
- `vercel.json`: correct `Content-Type` and long `Cache-Control` for `.pmtiles`,
  `Accept-Ranges` honoured, immutable caching for hashed assets.
- GitHub Actions workflow that runs the pipeline **manually only** (`workflow_dispatch`),
  not on every push — the pipeline is expensive and the data changes once a year at most.
- Privacy: keep the repo private, and document the real options for locking the site
  down. Be straight with the owner about which of these actually exist on the free tier
  versus which need a paid plan; verify before writing it down. If nothing free is
  adequate, say so and recommend the least-bad option rather than inventing one.
- **Test:** a cold deploy serves the map with no 404s and no CORS errors, and range
  requests against the PMTiles files return 206.

### A10 — Verification agent (independent)
- Does not see the other agents' reasoning. Gets only the repo and this file.
- Re-runs every test in §7, re-checks every licence in `sources.yaml` against the
  deployed attribution, and tries to break the map: zoom 0, zoom 16, offline, dark mode,
  360 px wide, every layer on at once.
- Writes `VERIFICATION.md` with pass/fail per item and a list of anything it could not
  confirm. The orchestrator does not call the project done until this file exists and
  every fail has either been fixed or explicitly accepted by the owner.

---

## 4. Execution order

```
A1 ──> A2 ──┬──> A3 (terrain) ──┐
            ├──> A4 (deposits) ─┼──> A6 (packaging) ──> A7 (map) ──> A9 (deploy) ──> A10
            └──> A5 (suitability)┘                        ↑
                                              A8 (design) ┘
```

A3, A4, and A5 run in parallel once raw data lands. A8 starts as soon as A6 publishes
`manifest.json` — it does not wait for real tiles, it works against placeholders. A10
runs last and runs alone.

---

## 5. Repository layout

```
/AGENTS.md              this file
/TASKS.md               orchestrator's live task log
/VERIFICATION.md        written by A10
/README.md              how to run the pipeline, how to deploy, what the data means
/pipeline/
  sources.yaml          pinned sources, licences, checksums
  suitability.yaml      weights and thresholds, the one place they live
  00_fetch.py 01_terrain.py 02_deposits.py 03_suitability.py 04_package.py
  raw/        gitignored
  derived/    gitignored
  tiles/      gitignored, uploaded by A6
/app/
  src/        TypeScript, MapLibre, UI
  public/data/  manifest.json, deposits.geojson, suitability.geojson
  public/tiles/ small PMTiles only
/vercel.json
```

---

## 6. Things that will go wrong — handle them up front

- **SRTM voids** in steep terrain. Fill them before computing slope or the slope raster
  gets spikes that read as cliffs.
- **Tile seams** at mosaic boundaries. Mosaic before reprojecting, not after.
- **WDPA licensing.** It is more restrictive than the other sources. Check whether you may
  redistribute the polygons at all; if not, use it as a mask input only and ship the
  resulting mask, not the source boundaries.
- **Deposit coordinates from scanned maps.** Covered in A4. The honest-precision rule is
  not optional; a sharp pin on a 5 km-accurate point is a lie told in pixels.
- **Vercel file limits.** Find out the real current numbers, do not assume. Test with the
  actual files before declaring the budget met.
- **PMTiles range requests through a CDN.** They usually work; verify on the deployed URL,
  not on localhost.
- **Suitability scores that look authoritative.** Put the weights on screen, with their
  date. A model whose assumptions are hidden is worse than no model.

---

## 7. Acceptance tests

The orchestrator runs all of these before declaring done. Each must pass or be explicitly
waived in writing by the owner.

1. `npm run build` produces a static export with no server functions.
2. The deployed site loads on a cold cache in under 4 s on a throttled 4G profile.
3. Elevation spot-checks (A3) within ±25 m at five named points.
4. Every deposit has a working source link; no deposit sits outside Ghana + buffer except
   offshore fields inside their licensed block.
5. No suitability polygon intersects a constrained polygon.
6. Classified area within 2% of Ghana's land area.
7. Attribution for every source is visible in the UI without scrolling past the fold of
   the About panel.
8. Dark mode: no unreadable text, no colour defined only inside a media query.
9. 360 px wide: no horizontal page scroll, all controls reachable.
10. No console errors, no network 404s, no third-party requests other than the pinned CDN
    and the object storage origin.
11. `VERIFICATION.md` exists and every item is pass or waived.

---

## 8. Out of scope

Routing, land registry or title data, anything that implies a parcel is legally available,
user accounts, commercial licensing, real-time anything, and mobile apps. If a request
would add one of these, stop and ask the owner first.
