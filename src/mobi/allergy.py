"""Hay fever: which allergy trees are in flower, and how many grow near each station.

There is no free measured pollen count for Vancouver (Open-Meteo's pollen
forecast covers Europe only), so this module does not say how much pollen is
in the air. It says which common allergy trees are usually in flower this
month, and how many of them the City's tree inventory places near each
station. Trees near a station are the pollen a rider meets first, and the
papers on urban tree maps (Valencia, Australia, New York) use tree inventories
the same way.

The trees are the ones UBC names for the Lower Mainland's tree pollen season
(alder, birch, willow, cottonwood, oak and cedar, February to June), plus
hazel, which starts in January. The order (hazel, then alder, then birch, then
oak) follows local allergists. The months are approximate: in one recent
year a warm winter started the season in late January, two to four weeks
early. Maples are left out:
UBC's list does not name them, and they are almost a quarter of the City's
trees (41,954 of 184,190), so they would make every station look the same.

Everything here is pure.
"""

import math

import pandas as pd

# Genus in the City's tree inventory: (plain name, months usually in flower).
POLLEN_TREES = {
    "CORYLUS": ("hazel", (1, 2, 3)),
    "ALNUS": ("alder", (2, 3, 4)),
    "THUJA": ("cedar", (2, 3, 4)),
    "POPULUS": ("cottonwood", (3, 4)),
    "BETULA": ("birch", (3, 4, 5)),
    "SALIX": ("willow", (3, 4, 5)),
    "QUERCUS": ("oak", (4, 5, 6)),
}
RADIUS_M = 200  # about two blocks

# Map bands of trees in flower within RADIUS_M, from none to many.
BANDS = [(0, "None nearby"), (1, "1–9 trees"), (10, "10–29 trees"), (30, "30 or more trees")]


def in_flower(month: int) -> list[str]:
    """Lists the genera usually in flower in a month (1 to 12)."""
    return [genus for genus, (_, months) in POLLEN_TREES.items() if month in months]


def coming_up(month: int, count: int = 2) -> list[tuple[int, list[str]]]:
    """Lists the next months, after this one, in which allergy trees start flowering.

    Args:
        month: The current month, 1 to 12.
        count: How many such months to return.

    Returns:
        Up to `count` tuples (month, genera that start flowering then), soonest
        first.
    """
    found = []
    for step in range(1, 13):
        upcoming = (month - 1 + step) % 12 + 1
        before = upcoming - 1 or 12
        starting = [genus for genus in in_flower(upcoming) if genus not in in_flower(before)]
        if starting:
            found.append((upcoming, starting))
        if len(found) == count:
            break
    return found


def map_genera(month: int) -> tuple[list[str], bool]:
    """Chooses the trees the hay fever map counts.

    Args:
        month: The current month, 1 to 12.

    Returns:
        A tuple (genera, in season): the genera in flower when there are any,
        otherwise every allergy genus, with in season False.
    """
    flowering = in_flower(month)
    return (flowering, True) if flowering else (list(POLLEN_TREES), False)


def names(genera: list[str]) -> str:
    """Words some genera as "alder", "alder and hazel" or "alder, birch and oak"."""
    words = [POLLEN_TREES[genus][0] for genus in genera]
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def trees_near(stations: pd.DataFrame, trees: pd.DataFrame, genera: list[str], radius_m: float = RADIUS_M) -> pd.DataFrame:
    """Counts the trees of some genera within a radius of each station.

    Args:
        stations: Stations with station_id, lat and lon.
        trees: Trees with genus, lat and lon (citydata.allergy_trees()).
        genera: The genera to count.
        radius_m: The radius in metres.

    Returns:
        One row per station: station_id, one count column per genus (named
        by the genus) and total.
    """
    result = pd.DataFrame({"station_id": stations["station_id"].to_numpy()})
    for genus in genera:
        result[genus] = 0
    result["total"] = 0
    trees = trees[trees["genus"].isin(genera)]
    if stations.empty or trees.empty:
        return result
    # Equirectangular distances: exact to well under 1 % over a few hundred metres.
    lat0 = math.radians(float(stations["lat"].mean()))
    metres_per_degree = 111_320.0
    dy = (trees["lat"].to_numpy()[None, :] - stations["lat"].to_numpy()[:, None]) * metres_per_degree
    dx = (trees["lon"].to_numpy()[None, :] - stations["lon"].to_numpy()[:, None]) * metres_per_degree * math.cos(lat0)
    near = dx**2 + dy**2 <= radius_m**2
    for genus in genera:
        result[genus] = near[:, (trees["genus"] == genus).to_numpy()].sum(axis=1)
    result["total"] = result[genera].sum(axis=1)
    return result


def band(count: int) -> str:
    """Puts a tree count into one of BANDS for the map legend."""
    word = BANDS[0][1]
    for low, label in BANDS:
        if count >= low:
            word = label
    return word
