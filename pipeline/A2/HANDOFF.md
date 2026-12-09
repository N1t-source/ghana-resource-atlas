# A2 acquisition handoff

Task 2.1 passed acquisition and verification. `00_fetch.py` is staged here for the orchestrator to place at
`pipeline/00_fetch.py`. It currently defaults to the canonical `pipeline/sources.yaml`
and `pipeline/raw/` from either location. Run it with Python 3.11 or later and PyYAML.

```powershell
python pipeline/00_fetch.py
python pipeline/00_fetch.py --verify-only
```

The downloader reads `selected` entries only. It retains interrupted downloads as
`.part` files, validates HTTP range responses, restarts from zero if a provider returns
the full file, and publishes each file after its pinned size and digest match. A failed
file produces a nonzero exit after independent files have been checked. `--source` can
be repeated to target selected source IDs.

## Acquisition

The first run verified 306 of the original 312 pins. Six SoilGrids paths hit a Windows
path-resolution race while workers created directories. The fetcher now normalizes the
equivalent Windows path forms before checking containment. The second run reverified all
306 files and acquired the six remaining SoilGrids files, plus the Ghana ADM1 archive
that the orchestrator added to the catalogue during the first run. It exited successfully.

| Selected source | Files | Verified bytes |
| --- | ---: | ---: |
| `copernicus-dem` | 36 | 1,379,384,358 |
| `ghana-adm0` | 1 | 75,894 |
| `ghana-adm1` | 1 | 14,329,062 |
| `ghana-adm2` | 1 | 27,505,966 |
| `osm-ghana` | 1 | 108,105,651 |
| `esa-worldcover` | 8 | 780,456,466 |
| `isric-soilgrids` | 225 | 152,289,543 |
| `chirps` | 30 | 177,735,920 |
| `jrc-surface-water` | 8 | 133,587,833 |
| `usgs-mrds` | 1 | 25,791,223 |
| `usgs-africa-minerals` | 1 | 138,139,197 |
| **Total** | **313** | **2,937,401,113** |

All byte counts matched existing pins.
`pipeline/raw/` is already Git-ignored and `git ls-files -- pipeline/raw` is empty.
The catalogue acquired is identified by SHA-256
`b056ce2a1f847a9da9d02114be64e0abf2ced209e39d26050b1fd54c9fdf9d95`.

## Tests

- The fetcher's offline verification passed for all 313 files without downloads. A
  separate checksum and byte-count pass confirmed every selected file and found no
  unexpected files beyond the acquisition lock and no partials.
- Controlled checks passed for HTTP 206 resumption after a truncated transfer, HTTP 200
  fallback, rejection of a malformed range, retry after a corrupt response, detection
  and repair of a same-size tampered file, promotion of a verified complete partial,
  idempotence, and concurrent writer exclusion.
- Windows path normalization passed with extended drive and UNC paths. A fresh-directory
  fixture acquired 200 files across 16 workers without failures or leftover partials.
- Both USGS archives passed their ZIP integrity checks. Ghana ADM0 parsed as one
  GeoJSON feature and ADM2 as 260 features.
