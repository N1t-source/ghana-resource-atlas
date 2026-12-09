"""Validate the released GeoJSON and optionally recheck its public source links."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from hashlib import sha256
import html
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from pyproj import Transformer
from shapely import transform
from shapely.geometry import Point, shape
from shapely.ops import unary_union


VALID_STATUSES = {"producing", "past", "exploration", "occurrence"}
VALID_GROUPS = {"gold", "bauxite", "ferrous", "industrial", "critical"}
REQUIRED_FIELDS = {
    "id", "name", "commodity", "commodity_group", "commodities", "status", "host_geology", "lat", "lon",
    "position_accuracy_m", "position_accuracy_note", "source_id", "source_url",
    "retrieved", "source_record_id", "placement", "also_in",
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def number(value: object) -> bool:
    return type(value) in {int, float} and math.isfinite(value)


def identity(record: dict) -> tuple[str, str]:
    provider, record_id = record["source_id"], record["source_record_id"]
    url = record["source_url"]
    parsed = urlsplit(url)
    require(parsed.scheme == "https", f"{record_id}: non-HTTPS link")
    if provider == "usgs-mrds":
        require(url == f"https://mrdata.usgs.gov/mrds/show-mrds.php?dep_id={record_id}", f"{record_id}: MRDS URL mismatch")
    elif provider == "usgs-africa-minerals":
        require(bool(re.fullmatch(r"GHd\d{3}", record_id)), f"{record_id}: unexpected Africa layer or ID")
        require(url == "https://doi.org/10.5066/P97EQWXP", f"{record_id}: Africa DOI mismatch")
    else:
        raise ValueError(f"{record_id}: unapproved source {provider}")
    date.fromisoformat(record["retrieved"])
    accuracy = record["position_accuracy_m"]
    require(
        accuracy is None or (type(accuracy) in {int, float} and math.isfinite(accuracy) and accuracy > 0),
        f"{record_id}: malformed accuracy",
    )
    require(bool(record["position_accuracy_note"]), f"{record_id}: missing accuracy explanation")
    return provider, record_id


def verify_geojson(path: Path, border: Path, report: Path) -> tuple[dict, dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    border_data = json.loads(border.read_text(encoding="utf-8"))
    evidence = json.loads(report.read_text(encoding="utf-8"))
    projector = Transformer.from_crs(4326, 32630, always_xy=True)
    border_union = unary_union([shape(feature["geometry"]) for feature in border_data["features"]])
    metric_border = transform(border_union, projector.transform, interleaved=False)
    allowed = metric_border.buffer(10_000)
    require(data["type"] == "FeatureCollection" and bool(data["features"]), "Expected a nonempty FeatureCollection")
    require(data["coverage"]["offshore"] == "pending", "Coverage state differs from this release's owner decision")
    records = {}
    ids = set()
    link_names: dict[str, set[str]] = {}
    status_counts = Counter()
    groups = Counter()
    for feature in data["features"]:
        props = feature["properties"]
        feature_id = props["id"]
        require(feature_id not in ids, f"{feature_id}: duplicate feature ID")
        ids.add(feature_id)
        require(feature["id"] == feature_id and feature["type"] == "Feature", f"{feature_id}: malformed feature")
        require(REQUIRED_FIELDS <= props.keys(), f"{feature_id}: missing properties")
        require(bool(props["name"]), f"{feature_id}: empty name")
        require(props["status"] in VALID_STATUSES, f"{feature_id}: uncontrolled status")
        require(props["commodity_group"] in VALID_GROUPS, f"{feature_id}: uncontrolled group")
        require(props["commodities"][0] == props["commodity"], f"{feature_id}: inconsistent primary commodity")
        status_counts[props["status"]] += 1
        groups[props["commodity_group"]] += 1

        require(feature["geometry"]["type"] == "Point", f"{feature_id}: unexpected geometry type")
        lon, lat = feature["geometry"]["coordinates"]
        require(number(lat) and number(lon), f"{feature_id}: invalid coordinates")
        point = Point(*projector.transform(lon, lat))
        require([lon, lat] == [props["lon"], props["lat"]], f"{feature_id}: coordinate mismatch")
        require(props["placement"] == "onshore", f"{feature_id}: unexpected offshore claim")
        require(allowed.covers(point), f"{feature_id}: outside Ghana + 10 km")

        alternate_ids = set()
        for alternate in props["also_in"]:
            alternate_point = Point(*projector.transform(alternate["lon"], alternate["lat"]))
            require(point.distance(alternate_point) <= 2_000, f"{feature_id}: alternate lies beyond 2 km")
            require(allowed.covers(alternate_point), f"{feature_id}: alternate lies outside Ghana + 10 km")
            alt_key = identity(alternate)
            alternate_ids.add(f"{alt_key[0]}-{alt_key[1].lower()}")
            if alternate["position_accuracy_m"] is not None:
                require(
                    props["position_accuracy_m"] is not None
                    and props["position_accuracy_m"] <= alternate["position_accuracy_m"],
                    f"{feature_id}: tighter alternate was discarded",
                )
        expected = {entry["id"] for entry in evidence["duplicates"].get(feature_id, [])}
        require(alternate_ids == expected, f"{feature_id}: alternate records differ from build evidence")

        for record in [props, *props["also_in"]]:
            key = identity(record)
            require(key not in records, f"{key}: reused source record")
            records[key] = record
            link_names.setdefault(record["source_url"], set()).add(record["name"])
    audited = {
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "features": len(data["features"]),
        "status_counts": dict(status_counts),
        "commodity_groups": dict(groups),
        "source_records": len(records),
        "unique_source_urls": len(link_names),
        "border_buffer_m": 10_000,
        "duplicate_radius_m": 2_000,
    }
    return audited, link_names


def check_link(item: tuple[str, set[str]]) -> dict:
    url, names = item
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=30) as response:
        body = response.read().decode("utf-8", errors="replace")
        final_url = response.geturl()
        status = response.status
    require(status == 200 and urlsplit(final_url).scheme == "https", f"{url}: unresolved")
    if "mrdata.usgs.gov" in url:
        heading = re.search(r"<h1(?: [^>]*)?>(.*?)</h1>", body, re.I | re.S)
        normalized_names = {" ".join(name.casefold().split()) for name in names}
        page_name = " ".join(html.unescape(heading.group(1)).casefold().split()) if heading else ""
        require(page_name in normalized_names, f"{url}: expected {names}, got {page_name!r}")
    else:
        require(
            "sciencebase.gov/catalog/item/607611a9d34e018b3201cbbf" in final_url
            and "Africa_GIS.gdb.zip" in body,
            f"{url}: DOI did not resolve to the pinned Africa release",
        )
    return {"url": url, "final_url": final_url, "http_status": status, "records": sorted(names)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("geojson", type=Path)
    parser.add_argument("border", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--check-links", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    evidence, links = verify_geojson(args.geojson, args.border, args.report)
    if args.check_links:
        evidence["links_checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with ThreadPoolExecutor(max_workers=4) as pool:
            evidence["links"] = list(pool.map(check_link, sorted(links.items())))
    output = json.dumps(evidence, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    print(f"Verified {evidence['features']} deposits and geometry for {evidence['source_records']} source records.")
    if args.check_links:
        print(f"Verified all {len(evidence['links'])} unique HTTPS source URLs with GET and content checks.")


if __name__ == "__main__":
    main()
