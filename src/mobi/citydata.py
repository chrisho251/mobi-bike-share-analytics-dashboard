"""City of Vancouver open data for the rider features: trees, bike routes, sights, streets.

These datasets change a few times a year at most, so they are downloaded once
with `python -m mobi.citydata` and kept as small files in src/mobi/data/. The
dashboard reads the files, never the City's API, so they cost no database
quota and keep working when the API is down. Run the command again to update
them.

Licence: Open Government Licence – Vancouver, which allows commercial use with
credit (ATTRIBUTION).

Everything except the download functions and main is pure.
"""

import csv
import json
import logging
import math
from functools import cache
from pathlib import Path

import pandas as pd

from mobi.allergy import POLLEN_TREES
from mobi.ingest import fetch_json

logger = logging.getLogger("citydata")

DATA_DIR = Path(__file__).resolve().parent / "data"
TREES_FILE = DATA_DIR / "allergy_trees.csv"
BIKEWAYS_FILE = DATA_DIR / "bikeways.json"
SIGHTS_FILE = DATA_DIR / "sights.csv"
STREETS_FILE = DATA_DIR / "streets.json"

API = "https://opendata.vancouver.ca/api/explore/v2.1/catalog/datasets"
ATTRIBUTION = "Contains information licensed under the Open Government Licence – Vancouver."

# Kinds of sight, in the order the map lists them.
PARK, ART, CULTURE = "Park", "Public art", "Museum, gallery or theatre"
SIGHT_KINDS = [PARK, ART, CULTURE]
CULTURE_TYPES = ("Museum/Gallery", "Theatre/Performance")

DECIMALS = 5  # about 1 m, more than enough for a map
SIMPLIFY_M = 2.0  # street lines drop points that move them by less than this

# Roads outside the City's network that riders cannot use or that leave the city.
NO_BIKES = {"TRANS CANADA HIGHWAY", "CASSIAR CONNECTOR", "ARTHUR LAING BRIDGE"}
# Street uses that are not open to traffic.
NOT_OPEN = {"Closed", "Leased"}


def _export(dataset: str, **params) -> list[dict]:
    """Downloads a whole dataset (or the rows a where clause keeps) as JSON."""
    return fetch_json(f"{API}/{dataset}/exports/json", params)


def _point(record: dict, field: str = "geo_point_2d") -> tuple[float, float] | None:
    """Returns a record's (lat, lon), or None when it has no location."""
    point = record.get(field)
    if not point:
        return None
    return round(point["lat"], DECIMALS), round(point["lon"], DECIMALS)


def parse_trees(records: list[dict]) -> pd.DataFrame:
    """Keeps the located trees of the genera in allergy.POLLEN_TREES.

    Args:
        records: Rows of the public-trees dataset with genus_name and
            geo_point_2d.

    Returns:
        One row per tree: genus (as in POLLEN_TREES), lat, lon.
    """
    rows = []
    for record in records:
        genus = (record.get("genus_name") or "").strip().upper()
        point = _point(record)
        if genus in POLLEN_TREES and point:
            rows.append({"genus": genus, "lat": point[0], "lon": point[1]})
    return pd.DataFrame(rows, columns=["genus", "lat", "lon"])


def parse_bikeways(features: list[dict]) -> list[dict]:
    """Keeps the active bike routes as plain lines.

    Args:
        features: GeoJSON features of the bikeways dataset.

    Returns:
        One dict per segment: type (e.g. "Protected Bike Lanes"), aaa (True
        when the City rates it comfortable for all ages and abilities), route
        (the bike route's name, such as "Seaside"), street, segment (the street it runs on: "Residential", "Arterial",
        "Off-street" and so on), one_way (True when bikes may ride it one way
        only) and line (a list of [lon, lat] points).
    """
    lines = []
    for feature in features:
        properties = feature.get("properties") or {}
        geometry = feature.get("geometry") or {}
        if properties.get("status") != "Active" or geometry.get("type") != "LineString":
            continue
        lines.append({
            "type": properties.get("bikeway_type") or "Bike route",
            "aaa": properties.get("aaa_network") == "YES",
            "route": properties.get("bike_route_name") or "",
            "street": properties.get("street_name") or "",
            "segment": properties.get("street_segment_type") or "",
            "one_way": properties.get("bikeway_direction") == "OW",
            "line": [[round(lon, DECIMALS), round(lat, DECIMALS)] for lon, lat in geometry["coordinates"]],
        })
    return lines


def _simplify(line: list[list[float]], tolerance_m: float = SIMPLIFY_M) -> list[list[float]]:
    """Drops the points of a line that move it by less than tolerance_m (Douglas-Peucker)."""
    if len(line) < 3:
        return line
    m_lon = 111_320 * math.cos(math.radians(line[0][1]))
    xy = [(lon * m_lon, lat * 111_320) for lon, lat in line]
    keep = [False] * len(line)
    keep[0] = keep[-1] = True
    stack = [(0, len(line) - 1)]
    while stack:
        first, last = stack.pop()
        (x0, y0), (x1, y1) = xy[first], xy[last]
        span = math.hypot(x1 - x0, y1 - y0) or 1e-9
        far, index = 0.0, None
        for i in range(first + 1, last):
            off = abs((x1 - x0) * (y0 - xy[i][1]) - (x0 - xy[i][0]) * (y1 - y0)) / span
            if off > far:
                far, index = off, i
        if index is not None and far > tolerance_m:
            keep[index] = True
            stack += [(first, index), (index, last)]
    return [point for point, kept in zip(line, keep) if kept]


def _line(geometry: dict | None) -> list[list[float]] | None:
    """Returns a LineString's points rounded and simplified, or None for other shapes."""
    if not geometry or geometry.get("type") != "LineString":
        return None
    return _simplify([[round(lon, DECIMALS), round(lat, DECIMALS)] for lon, lat in geometry["coordinates"]])


def parse_streets(public: list[dict], non_city: list[dict], one_way: list[dict]) -> list[dict]:
    """Combines the City's streets and the roads it does not run into one network.

    Args:
        public: GeoJSON features of the public-streets dataset (hblock,
            streetuse), one per block.
        non_city: GeoJSON features of the non-city-streets dataset
            (streetname, type: "Private" or "Other Non-City"), such as
            Stanley Park Drive and the bridges. Highways are left out.
        one_way: GeoJSON features of the one-way-streets dataset; they repeat
            blocks of public, with the same lines.

    Returns:
        One dict per block: use ("Residential", "Collector", "Secondary
        Arterial", "Arterial", "Recreational", "Private road" or "Other
        road"), street, one_way and line (a list of [lon, lat] points).
    """
    one_way_lines = {
        tuple(map(tuple, line)) for feature in one_way if (line := _line(feature.get("geometry")))
    }
    blocks = []
    for feature in public:
        properties = feature.get("properties") or {}
        line = _line(feature.get("geometry"))
        if line and properties.get("streetuse") not in NOT_OPEN:
            blocks.append({
                "use": properties.get("streetuse") or "Residential", "street": properties.get("hblock") or "",
                "one_way": tuple(map(tuple, line)) in one_way_lines, "line": line,
            })
    for feature in non_city:
        properties = feature.get("properties") or {}
        line = _line(feature.get("geometry"))
        name = properties.get("streetname") or ""
        if line and name not in NO_BIKES:
            use = "Private road" if properties.get("type") == "Private" else "Other road"
            blocks.append({"use": use, "street": name.title(), "one_way": False, "line": line})
    return blocks


def parse_sights(parks: list[dict], art: list[dict], culture: list[dict]) -> pd.DataFrame:
    """Combines parks, public art and cultural venues into one list.

    Args:
        parks: Rows of the parks dataset (name, googlemapdest).
        art: Rows of the public-art dataset (title_of_work, type, status,
            geo_point_2d). Only works still in place are kept.
        culture: Rows of the cultural-spaces dataset (cultural_space_name,
            type, year, active_space, geo_point_2d). The dataset repeats
            venues once per survey year; only the latest year is kept.

    Returns:
        One row per sight: kind (one of SIGHT_KINDS), name, detail, lat, lon.
    """
    rows = []
    for park in parks:
        point = _point(park, "googlemapdest")
        if point:
            rows.append({"kind": PARK, "name": park.get("name") or "Park", "detail": "Park", "lat": point[0], "lon": point[1]})
    for work in art:
        point = _point(work)
        if point and work.get("status") == "In place":
            rows.append({
                "kind": ART, "name": work.get("title_of_work") or "Public art",
                "detail": work.get("type") or "Public art", "lat": point[0], "lon": point[1],
            })
    venues = [v for v in culture if v.get("type") in CULTURE_TYPES and v.get("active_space") == "Yes"]
    latest = max((v.get("year") or "" for v in venues), default="")
    for venue in venues:
        point = _point(venue)
        if point and venue.get("year") == latest:
            rows.append({
                "kind": CULTURE, "name": venue.get("cultural_space_name") or "Venue",
                "detail": venue["type"].replace("/", " or ").capitalize(), "lat": point[0], "lon": point[1],
            })
    frame = pd.DataFrame(rows, columns=["kind", "name", "detail", "lat", "lon"])
    return frame.drop_duplicates(["kind", "name"]).reset_index(drop=True)


def download() -> None:
    """Downloads the datasets and writes them to DATA_DIR.

    Raises:
        requests.RequestException: If the City's API cannot be reached.
    """
    DATA_DIR.mkdir(exist_ok=True)
    genera = ", ".join(f'"{genus}"' for genus in POLLEN_TREES)
    trees = parse_trees(_export("public-trees", select="genus_name,geo_point_2d", where=f"genus_name IN ({genera})"))
    trees.sort_values(["genus", "lat", "lon"]).to_csv(TREES_FILE, index=False, lineterminator="\n")
    logger.info("%d allergy trees", len(trees))

    geojson = fetch_json(f"{API}/bikeways/exports/geojson")
    bikeways = parse_bikeways(geojson["features"])
    BIKEWAYS_FILE.write_text(json.dumps(bikeways, separators=(",", ":")), encoding="utf-8")
    logger.info("%d bike route segments", len(bikeways))

    sights = parse_sights(
        _export("parks", select="name,googlemapdest"),
        _export("public-art", select="title_of_work,type,status,geo_point_2d"),
        _export("cultural-spaces", select="cultural_space_name,type,year,active_space,geo_point_2d"),
    )
    sights.to_csv(SIGHTS_FILE, index=False, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    logger.info("%d sights", len(sights))

    streets = parse_streets(
        fetch_json(f"{API}/public-streets/exports/geojson")["features"],
        fetch_json(f"{API}/non-city-streets/exports/geojson")["features"],
        fetch_json(f"{API}/one-way-streets/exports/geojson")["features"],
    )
    STREETS_FILE.write_text(json.dumps(streets, separators=(",", ":")), encoding="utf-8")
    logger.info("%d street blocks", len(streets))


@cache
def allergy_trees() -> pd.DataFrame:
    """Reads the allergy trees file (genus, lat, lon); empty if it is missing."""
    if not TREES_FILE.exists():
        logger.warning("%s is missing: run python -m mobi.citydata", TREES_FILE)
        return pd.DataFrame(columns=["genus", "lat", "lon"])
    return pd.read_csv(TREES_FILE)


@cache
def bikeways() -> tuple[dict, ...]:
    """Reads the bike routes file; empty if it is missing."""
    if not BIKEWAYS_FILE.exists():
        logger.warning("%s is missing: run python -m mobi.citydata", BIKEWAYS_FILE)
        return ()
    return tuple(json.loads(BIKEWAYS_FILE.read_text(encoding="utf-8")))


@cache
def sights() -> pd.DataFrame:
    """Reads the sights file (kind, name, detail, lat, lon); empty if it is missing."""
    if not SIGHTS_FILE.exists():
        logger.warning("%s is missing: run python -m mobi.citydata", SIGHTS_FILE)
        return pd.DataFrame(columns=["kind", "name", "detail", "lat", "lon"])
    return pd.read_csv(SIGHTS_FILE)


@cache
def streets() -> tuple[dict, ...]:
    """Reads the streets file; empty if it is missing."""
    if not STREETS_FILE.exists():
        logger.warning("%s is missing: run python -m mobi.citydata", STREETS_FILE)
        return ()
    return tuple(json.loads(STREETS_FILE.read_text(encoding="utf-8")))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    download()
