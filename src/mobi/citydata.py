"""City of Vancouver open data for the rider features: allergy trees.

The datasets change a few times a year at most, so they are downloaded once
with `python -m mobi.citydata` and kept as small files in src/mobi/data/. The
dashboard reads the files, never the City's API, so they cost no database
quota and keep working when the API is down. Run the command again to update
them.

Licence: Open Government Licence – Vancouver, which allows commercial use with
credit (ATTRIBUTION).

Everything except the download and the loaders is pure.
"""

import logging
from functools import cache
from pathlib import Path

import pandas as pd

from mobi.allergy import POLLEN_TREES
from mobi.ingest import fetch_json

logger = logging.getLogger("citydata")

DATA_DIR = Path(__file__).resolve().parent / "data"
TREES_FILE = DATA_DIR / "allergy_trees.csv"

API = "https://opendata.vancouver.ca/api/explore/v2.1/catalog/datasets"
ATTRIBUTION = "Contains information licensed under the Open Government Licence – Vancouver."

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


@cache
def allergy_trees() -> pd.DataFrame:
    """Reads the allergy trees file (genus, lat, lon); empty if it is missing."""
    if not TREES_FILE.exists():
        logger.warning("%s is missing: run python -m mobi.citydata", TREES_FILE)
        return pd.DataFrame(columns=["genus", "lat", "lon"])
    return pd.read_csv(TREES_FILE)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    download()
