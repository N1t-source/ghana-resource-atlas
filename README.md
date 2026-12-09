# Ghana Resource Atlas

A private, static web map of Ghana: shaded relief from public elevation data, known
mineral and hydrocarbon occurrences from public databases, and a derived land-suitability
layer (buildable / farmable / constrained). Personal study project, not commercial.

- **Brief for the coding agent:** `AGENTS.md` — read it first.
- **Visual reference:** `design/mockup-atlas.html` — open it in a browser. Sample data.
- **Pipeline:** `pipeline/` — offline geoprocessing, runs once, outputs static files.
- **App:** `app/` — MapLibre + PMTiles, static export, deployed to Vercel.

Nothing here runs a server. The pipeline is run by hand when the source data changes;
the deployed site is files on a CDN.

## Stack decision

Use Vite with TypeScript and pin MapLibre GL JS to `5.24.1`. The atlas is a single page
with URL-hash state, so Vite provides the static build without a routing framework.
MapLibre reads precomputed PMTiles archives using HTTP range requests.

## Vercel Hobby limits and access

Vercel documents a 100 MB limit for CLI static uploads, 10 GB of retained deployment
storage per Hobby team, and 100 GB per month of Fast Data Transfer. The atlas keeps its
total hosted build under 90 MB. Verify the largest file and the actual upload on the
deployment path, and serve oversized archives from a range-capable object origin.
[Upload limits](https://vercel.com/docs/limits#static-file-uploads) ·
[Deployment storage](https://vercel.com/docs/deployment-storage) ·
[Transfer allowance](https://vercel.com/pricing)

Keep the Git repository private. Enable Vercel Authentication for **All Deployments**
on Hobby before deploying the atlas, then verify access with an owner session and
denial without one. [Production protection on Hobby](https://vercel.com/changelog/protect-production-deployments-for-free-on-every-plan)

## Acquire the offline inputs

Run these commands from the repo root with Python 3.11 or later and PyYAML installed.

```powershell
python pipeline/00_fetch.py
python pipeline/00_fetch.py --verify-only
```

The catalogue pins 361 files from 11 selected sources. A fresh acquisition requires
about 2.96 GB for raw inputs. Interrupted downloads can resume and completed files are
checked against their pinned size and checksum. Git ignores `pipeline/raw/`.

The suitability constraint uses mapped OpenStreetMap protected areas and national
parks. Coverage differs from the World Database on Protected Areas. The atlas shows
offshore coverage as pending if no field meets the provenance and block-containment
checks for release.

## Deposits and terrain

The onshore layer contains 36 sites from 47 USGS source records. The retained records
give no measured horizontal accuracy. Each feature carries its source reference and
an accuracy note. Historical exploration and occurrence records describe the source
release. Current production status requires separate evidence.

Rebuild the deposit layer from the acquired inputs with the recorded UTC acquisition
date. Install the pinned versions listed in the [A4 handoff](pipeline/A4/HANDOFF.md).

```powershell
python pipeline/02_deposits.py --acquired 2026-12-09
python pipeline/A4/verify_deposits.py app/public/data/deposits.geojson pipeline/raw/ghana-adm0/geoBoundaries-GHA-ADM0.geojson pipeline/A4/build-evidence.json --check-links
```

The terrain is a 30 m Copernicus digital surface model in UTM zone 30N. Trees and
buildings can influence the local height. The source uses EGM2008 for elevations.
The buffered DEM measured 903.9 m at the surveyed Leklata checkpoint and 575.0 m at
the commonly climbed Afadja summit. The five approved elevation samples passed the
25 m tolerance. [Terrain evidence](pipeline/A3/surfaces-verification.json)
