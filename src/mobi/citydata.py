"""City of Vancouver open data for the rider features: trees, bike routes, sights.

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

API = "https://opendata.vancouver.ca/api/explore/v2.1/catalog/datasets"
ATTRIBUTION = "Contains information licensed under the Open Government Licence – Vancouver."

# Kinds of sight, in the order the map lists them.
PARK, ART, CULTURE = "Park", "Public art", "Museum, gallery or theatre"
SIGHT_KINDS = [PARK, ART, CULTURE]
CULTURE_TYPES = ("Museum/Gallery", "Theatre/Performance")

DECIMALS = 5  # about 1 m, more than enough for a map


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
        when the City rates it comfortable for all ages and abilities), street
        and line (a list of [lon, lat] points).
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
            "street": properties.get("street_name") or "",
            "line": [[round(lon, DECIMALS), round(lat, DECIMALS)] for lon, lat in geometry["coordinates"]],
        })
    return lines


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
    """Downloads the three datasets and writes them to DATA_DIR.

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


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    download()
