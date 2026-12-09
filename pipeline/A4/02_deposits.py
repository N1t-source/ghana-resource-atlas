"""Build the atlas's onshore deposit points from the selected USGS releases."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, field
from datetime import date
import hashlib
import io
import json
import math
from pathlib import Path
import re
import tempfile
import unicodedata
from urllib.parse import urlsplit
import warnings
from zipfile import ZipFile

from pyogrio.raw import read as read_gdb
from pyproj import Transformer
from shapely import Point, transform, union_all
from shapely.geometry import shape
import yaml


PIPELINE = next(folder for folder in Path(__file__).resolve().parents if (folder / "sources.yaml").is_file())
MRDS = "usgs-mrds"
AFRICA = "usgs-africa-minerals"
BOUNDARY = "ghana-adm0"
METRIC_CRS = "EPSG:32630"
BORDER_BUFFER_M = 10_000
DUPLICATE_RADIUS_M = 2_000
OFFSHORE_NOTE = "Offshore oil and gas coverage pending verification."
AFRICA_DEPOSITS = "AFR_Mineral_Deposits"
AFRICA_EXPLORATION = "AFR_Mineral_Exploration"

# Known fallback locations used for many unrelated Ghana MRDS records.
REGIONAL_PLACEHOLDERS = {(-1.20585, 7.96085), (-0.42393, 6.40497), (-0.97126, 9.35393)}
MRDS_REVIEW = {
    "10038681": "Detail page locates the town of Axim using a gazetteer.",
    "10093350": "Detail page locates the Gold Coast using a gazetteer.",
    "10183486": "Detail page locates the town of Bole.",
    "10255887": "Detail page locates the town of Bibiani.",
}
AFRICA_REVIEW = {"GHd001": "Tema corresponds to the aluminum processing location in MRDS."}

COMMODITY_GROUPS = {
    "gold": "gold",
    "bauxite": "bauxite",
    "manganese": "ferrous",
    "iron": "ferrous",
    "limestone": "industrial",
    "salt": "industrial",
    "silica": "industrial",
    "diamond": "critical",
    "gallium": "critical",
    "lithium": "critical",
    "nickel": "critical",
    "platinum": "critical",
    "copper": "critical",
    "silver": "critical",
    "tellurium": "critical",
    "titanium": "critical",
    "tin": "critical",
    "arsenic": "critical",
}
MRDS_STATUS = {"Past Producer": "past", "Prospect": "exploration"}


@dataclass
class Deposit:
    source_id: str
    record_id: str
    name: str
    aliases: tuple[str, ...]
    lon: float
    lat: float
    commodities: tuple[str, ...]
    host_geology: str | None
    source_url: str
    retrieved: str
    source_status: str | None = None
    status: str = "occurrence"
    position_accuracy_m: int | None = None
    position_accuracy_note: str = "The source supplies no measured horizontal accuracy."
    deposit_type: str | None = None
    original_source: str | None = None
    projected: Point = field(init=False, repr=False)

    @property
    def id(self) -> str:
        return f"{self.source_id}-{self.record_id.lower()}"

    def source_record(self) -> dict:
        return {
            "source_id": self.source_id,
            "source_record_id": self.record_id,
            "source_url": self.source_url,
            "retrieved": self.retrieved,
            "name": self.name,
            "source_status": self.source_status,
            "position_accuracy_m": self.position_accuracy_m,
            "position_accuracy_note": self.position_accuracy_note,
            "original_source": self.original_source,
        }

    def feature(self, alternates: list[Deposit]) -> dict:
        return {
            "type": "Feature",
            "id": self.id,
            "geometry": {"type": "Point", "coordinates": [self.lon, self.lat]},
            "properties": {
                **self.source_record(),
                "id": self.id,
                "commodity": self.commodities[0],
                "commodity_group": COMMODITY_GROUPS[self.commodities[0]],
                "commodities": list(self.commodities),
                "status": self.status,
                "host_geology": self.host_geology,
                "deposit_type": self.deposit_type,
                "lat": self.lat,
                "lon": self.lon,
                "placement": "onshore",
                "also_in": [
                    {**record.source_record(), "lon": record.lon, "lat": record.lat}
                    for record in alternates
                ],
            },
        }


def pinned_file(catalogue: dict, raw: Path, source_id: str) -> tuple[Path, dict, str | None]:
    source = catalogue["sources"][source_id]
    if source["state"] != "selected" or len(source["files"]) != 1:
        raise ValueError(f"Expected one selected file for {source_id}")
    pin = source["files"][0]
    root = (raw / source_id).resolve()
    path = (root / pin["path"]).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Pinned file is outside its raw source directory: {path}")
    with path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, pin["checksum"]["algorithm"]).hexdigest()
    if path.stat().st_size != pin["bytes"] or checksum != pin["checksum"]["value"]:
        raise ValueError(f"Pin mismatch: {path}")

    # A provider digest pin may have no recorded download date at catalogue time.
    return path, source, pin.get("retrieved")


def retrieval_date(catalogue_date: str | None, acquired: str | None) -> str:
    value = catalogue_date or acquired
    if not value:
        raise ValueError("The archive has no retrieval date. Supply its UTC acquisition date with --acquired.")
    return date.fromisoformat(value).isoformat()


def clean(value: object) -> str:
    return " ".join(str(value or "").split())


def aliases(value: str) -> tuple[str, ...]:
    return tuple(name.strip() for name in re.split(r"[,;]", value) if name.strip())


def name_key(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    words = re.findall(r"[a-z0-9]+", value)
    while len(words) > 1 and words[-1] in {"concession", "deposit", "deposits", "mine", "project"}:
        words.pop()
    return " ".join(words)


def deposit_name_key(value: str, commodity: str) -> str:
    normalized = name_key(value)
    label, _, suffix = normalized.rpartition(" ")
    return label if label and suffix == commodity else normalized


def tokens(values: list[str]) -> tuple[str, ...]:
    names = (word.strip().casefold() for value in values for word in re.split(r"[,;]", value))
    # Both inputs label the ore commodity as Aluminum in known bauxite records.
    return tuple(dict.fromkeys("bauxite" if name == "aluminum" else name for name in names if name))


def valid_coordinates(lon: float, lat: float) -> bool:
    return math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90


def read_mrds(path: Path, retrieved: str, rejected: dict) -> list[Deposit]:
    with ZipFile(path) as archive, archive.open("mrds.csv") as stream:
        records = list(
            row for row in csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig", errors="strict"))
            if clean(row["country"]).casefold() == "ghana"
        )

    coordinate_names = defaultdict(set)
    for row in records:
        coordinate_names[(clean(row["longitude"]), clean(row["latitude"]))].add(name_key(row["site_name"]))

    result = []
    for row in records:
        record_id = clean(row["dep_id"])
        site_name = clean(row["site_name"])
        status = clean(row["dev_stat"])
        source_url = row["url"]
        coord_text = clean(row["longitude"]), clean(row["latitude"])
        try:
            lon, lat = map(float, coord_text)
        except ValueError:
            rejected[f"{MRDS}-{record_id}"] = "Missing or invalid position."
            continue
        commodities = tokens([clean(row[column]) for column in ("commod1", "commod2", "commod3")])
        if record_id in MRDS_REVIEW:
            reason = MRDS_REVIEW[record_id]
        elif not valid_coordinates(lon, lat):
            reason = "Missing or invalid position."
        elif (lon, lat) in REGIONAL_PLACEHOLDERS:
            reason = "Repeated regional fallback position."
        elif status == "Plant":
            reason = "MRDS classifies this record as a processing plant."
        elif len(coordinate_names[coord_text]) > 1:
            reason = "Unresolved shared position among differently named records."
        elif site_name.casefold() in {"", "unknown"}:
            reason = "Unnamed occurrence."
        elif not commodities or commodities[0] not in COMMODITY_GROUPS:
            reason = "Source did not identify a supported primary commodity."
        else:
            expected_url = f"https://mrdata.usgs.gov/mrds/show-mrds.php?dep_id={record_id}"
            if source_url != expected_url:
                raise ValueError(f"Unexpected MRDS record URL for {record_id}")
            result.append(Deposit(
                source_id=MRDS, record_id=record_id, name=site_name, aliases=aliases(clean(row["names"])),
                lon=lon, lat=lat, commodities=tuple(value for value in commodities if value in COMMODITY_GROUPS),
                host_geology=" · ".join(filter(None, (clean(row["hrock_unit"]), clean(row["hrock_type"])))) or None,
                source_url=source_url, retrieved=retrieved, source_status=status or None,
                status=MRDS_STATUS.get(status, "occurrence"), deposit_type=clean(row["dep_type"]) or None,
            ))
            continue
        rejected[f"{MRDS}-{record_id}"] = reason
    return result


def ghana_gdb_rows(path: Path, layer: str, columns: list[str]) -> list[dict]:
    # Explicitly select Country because OpenFileGDB uses it in the WHERE clause.
    # Geometry comes from the published WGS84 coordinate attributes. The
    # FileGDB's unsupported M coordinate has no role in the output.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=r"Measured \(M\) geometry types are not supported.*")
        info, _, _, values = read_gdb(
            f"zip://{path.as_posix()}!Africa_GIS.gdb", layer=layer, where="Country = 'Ghana'",
            columns=["Country", *columns], read_geometry=False,
        )
    if info["crs"] != "EPSG:4326":
        raise ValueError(f"Unexpected coordinate reference system in {layer}: {info['crs']}")
    return [dict(zip(info["fields"], row)) for row in zip(*values)]


def read_africa(path: Path, source_url: str, retrieved: str, rejected: dict) -> list[Deposit]:
    exploration = ghana_gdb_rows(path, AFRICA_EXPLORATION, ["FeatureUID", "InfSource1"])
    for row in exploration:
        rejected[f"{AFRICA}-{row['FeatureUID'].lower()}"] = (
            "Unpublished WMED lineage. Point-level origin in an eligible location source is unverified."
        )

    commodity_columns = [f"DsgAttr{index:02}" for index in range(1, 9)]
    rows = ghana_gdb_rows(path, AFRICA_DEPOSITS, [
        "FeatureUID", "FeatureNam", "NameVar", "Longitude", "Latitude", "InfSource1",
        "DsgAttr09", *commodity_columns,
    ])
    result = []
    for row in rows:
        record_id = row["FeatureUID"]
        lon, lat = float(row["Longitude"]), float(row["Latitude"])
        reference = clean(row["InfSource1"])
        deposit_type = clean(row["DsgAttr09"])
        commodities = tokens([clean(row[column]) for column in commodity_columns])
        if deposit_type == "Ga in Bauxite":
            commodities = ("bauxite", *commodities)
        if record_id in AFRICA_REVIEW:
            reason = AFRICA_REVIEW[record_id]
        elif not valid_coordinates(lon, lat):
            reason = "Missing or invalid position."
        elif (lon, lat) in REGIONAL_PLACEHOLDERS:
            reason = "Repeated regional fallback position inherited from an upstream inventory."
        elif not reference.startswith(("USGS PP1802 ", "USGS OFR2005-1294 ")):
            reason = "Point origin lacks an eligible published USGS reference."
        elif not commodities or commodities[0] not in COMMODITY_GROUPS:
            reason = "Source did not identify a supported primary commodity."
        else:
            result.append(Deposit(
                source_id=AFRICA, record_id=record_id, name=clean(row["FeatureNam"]),
                aliases=aliases(clean(row["NameVar"])), lon=lon, lat=lat,
                commodities=tuple(value for value in commodities if value in COMMODITY_GROUPS),
                host_geology=None, source_url=source_url, retrieved=retrieved,
                deposit_type=deposit_type or None, original_source=reference,
                position_accuracy_note="Generalized USGS compilation. No measured horizontal accuracy is published.",
            ))
            continue
        rejected[f"{AFRICA}-{record_id.lower()}"] = reason
    return result


def ghana_boundary(path: Path, to_metric: Transformer):
    data = json.loads(path.read_text(encoding="utf-8"))
    boundary = union_all([shape(item["geometry"]) for item in data["features"]])
    if boundary.is_empty or not boundary.is_valid or boundary.geom_type not in {"Polygon", "MultiPolygon"}:
        raise ValueError("Expected a valid national boundary polygon.")
    return transform(boundary, to_metric.transform, interleaved=False)


def deduplicate(records: list[Deposit]) -> list[tuple[Deposit, list[Deposit]]]:
    def rank(record: Deposit) -> tuple:
        # Documented error takes precedence. Where both values are unknown,
        # prefer the independently citable Africa compilation, then a stable ID.
        accuracy = record.position_accuracy_m
        return accuracy if accuracy is not None else math.inf, record.source_id != AFRICA, record.id

    def match(a: Deposit, b: Deposit, distance: float) -> int:
        if distance > DUPLICATE_RADIUS_M:
            return 0
        a_commodity, b_commodity = a.commodities[0], b.commodities[0]
        a_name = deposit_name_key(a.name, a_commodity)
        b_name = deposit_name_key(b.name, b_commodity)
        if a_name == b_name:
            return 2
        # Treat publisher aliases as corroboration only when records also
        # agree on primary commodity. Shared regional names can be ambiguous.
        return int(a_commodity == b_commodity and (
            a_name in {deposit_name_key(alias, b_commodity) for alias in b.aliases}
            or b_name in {deposit_name_key(alias, a_commodity) for alias in a.aliases}
        ))

    groups: list[tuple[Deposit, list[Deposit]]] = []
    for record in sorted(records, key=rank):
        matches = []
        for index, (primary, _) in enumerate(groups):
            distance = primary.projected.distance(record.projected)
            strength = match(primary, record, distance)
            if strength:
                matches.append((-strength, distance, index))
        if matches:
            _, _, index = min(matches)
            groups[index][1].append(record)
        else:
            groups.append((record, []))
    return groups


def atomic_json(path: Path, payload: dict, *, indent: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False,
    ) as stream:
        temporary = Path(stream.name)
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False, indent=indent, sort_keys=True)
            stream.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalogue", type=Path, default=PIPELINE / "sources.yaml")
    parser.add_argument("--raw", type=Path, default=PIPELINE / "raw")
    parser.add_argument("--output", type=Path, default=PIPELINE.parent / "app/public/data/deposits.geojson")
    parser.add_argument("--report", type=Path, help="Optional filtering and duplicate audit JSON.")
    parser.add_argument("--acquired", help="UTC acquisition date of a fully verified input without a catalogue retrieval date.")
    args = parser.parse_args()

    catalogue = yaml.safe_load(args.catalogue.read_text(encoding="utf-8"))
    border_file, _, _ = pinned_file(catalogue, args.raw, BOUNDARY)
    mrds_file, _, mrds_date = pinned_file(catalogue, args.raw, MRDS)
    africa_file, africa_source, africa_date = pinned_file(catalogue, args.raw, AFRICA)
    rejected: dict[str, str] = {}
    mrds_records = read_mrds(mrds_file, retrieval_date(mrds_date, args.acquired), rejected)
    africa_records = read_africa(
        africa_file, africa_source["source_url"], retrieval_date(africa_date, args.acquired), rejected,
    )
    to_metric = Transformer.from_crs("EPSG:4326", METRIC_CRS, always_xy=True)
    border = ghana_boundary(border_file, to_metric)
    border_buffer = border.buffer(BORDER_BUFFER_M)
    contained = []
    for record in [*mrds_records, *africa_records]:
        record.projected = Point(*to_metric.transform(record.lon, record.lat))
        if border_buffer.covers(record.projected):
            contained.append(record)
        else:
            rejected[record.id] = f"Position lies {border.distance(record.projected):.0f} m from the Ghana boundary."

    groups = sorted(deduplicate(contained), key=lambda group: group[0].id)
    if not groups:
        raise ValueError("No eligible deposits survived the source and spatial checks.")
    features = [record.feature(duplicates) for record, duplicates in groups]
    if len({entry["id"] for entry in features}) != len(features):
        raise ValueError("Duplicate output ID.")
    if any(urlsplit(entry["properties"]["source_url"]).scheme != "https" for entry in features):
        raise ValueError("Expected HTTPS source URLs.")

    payload = {
        "type": "FeatureCollection",
        "coverage": {"onshore": "published", "offshore": "pending", "offshore_note": OFFSHORE_NOTE},
        "features": features,
    }
    if args.report:
        report = {
            "buffer_m": BORDER_BUFFER_M,
            "duplicate_radius_m": DUPLICATE_RADIUS_M,
            "metric_crs": METRIC_CRS,
            "selected_by_source": Counter(record.source_id for record, _ in groups),
            "excluded": rejected,
            "duplicates": {primary.id: [
                {"id": duplicate.id, "distance_m": round(primary.projected.distance(duplicate.projected), 1)}
                for duplicate in duplicates
            ] for primary, duplicates in groups if duplicates},
            "outside_unbuffered_border": {
                primary.id: round(border.distance(primary.projected), 1) for primary, _ in groups
                if not border.covers(primary.projected)
            },
        }
        atomic_json(args.report, report, indent=2)
    atomic_json(args.output, payload)
    print(f"Wrote {len(features)} deposits to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
