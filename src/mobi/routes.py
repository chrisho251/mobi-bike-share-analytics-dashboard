"""Plans bike rides between two stations on the City of Vancouver's streets.

The network joins the City's street blocks, the roads it does not run (such
as Stanley Park Drive and the bridges) and its bike routes, including the
off-street paths such as the Seawall. Line ends closer than SNAP_M meet at
one corner. Every way is one of four kinds:

* all-ages bike route: rated comfortable for all ages and abilities by the
  City (protected lanes, the Seawall, most greenways);
* other bike route: painted lanes and local-street bikeways;
* quiet street: residential streets, lanes and private roads;
* busy street: arterials and collectors without a bike route, and shared
  lanes on them. There is no free live traffic feed for Vancouver, so the
  street type stands in for traffic.

A ride is planned four ways (PROFILES), and each route is described by its
length, the kinds of way it uses, the allergy trees in flower along it and
the sights near it. Identical routes are merged.

Known gaps: the City's data does not cover UBC's campus; one-way streets
are known but not their direction, so calm routes avoid them; hills are not
counted.

Everything here is pure: the network is built from the parsed City data.
"""

import heapq
import math
import re
from dataclasses import dataclass, field
from functools import cached_property

import numpy as np
import pandas as pd

from mobi.citydata import PARK

SNAP_M = 8.0  # line ends closer than this meet at one corner
STATION_REACH_M = 300.0  # a station farther than this from any street cannot be routed
TREE_REACH_M = 15.0  # trees this close to a way count as along it
SIGHT_REACH_M = 100.0  # sights this close to a way count as on the way
SAMPLE_M = 10.0  # ways are sampled this often to find trees and sights near them
SPEED_KMH = 15.0  # an easy riding pace, for the minutes shown

M_LAT = 111_320.0  # metres per degree of latitude
M_LON = M_LAT * math.cos(math.radians(49.26))  # metres per degree of longitude in Vancouver

ALL_AGES, BIKE_ROUTE, QUIET, BUSY = "all_ages", "bike_route", "quiet", "busy"
KINDS = [ALL_AGES, BIKE_ROUTE, QUIET, BUSY]
KIND_WORDS = {
    ALL_AGES: "All-ages bike routes",
    BIKE_ROUTE: "Other bike routes",
    QUIET: "Quiet streets",
    BUSY: "Busy streets",
}
BUSY_USES = {"Collector", "Secondary Arterial", "Arterial", "Other road"}
BUSY_SEGMENTS = {"Collector", "Sec Arterial", "Arterial"}
COMPASS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}

DIRECT, CALM, LOW_POLLEN, SCENIC = "Most direct", "Calmest", "Fewest allergy trees", "Most scenic"
PROFILES = [CALM, DIRECT, LOW_POLLEN, SCENIC]
PROFILE_WHY = {
    CALM: "keeps to bike routes and quiet streets, away from busy ones",
    DIRECT: "the shortest ride on streets and paths bikes may use",
    LOW_POLLEN: "the calm route, steered away from allergy trees in flower",
    SCENIC: "the calm route, steered along the Seaside route, greenways, off-street paths and parks",
}

# Cost of a metre of each kind on the calm routes; the direct route counts metres only.
CALM_COST = {ALL_AGES: 1.0, BIKE_ROUTE: 1.15, QUIET: 1.3, BUSY: 2.5}
ONE_WAY_COST = 1.5  # one-way street without a bike route: the direction is not known
TREE_COST_M = 30.0  # each tree in flower along a way costs as much as 30 m more riding
SCENIC_FACTOR = 0.6  # scenic ways count 40 % shorter on the scenic route
SCENIC_ROUTES = ("Seaside",)  # bike routes along the water; greenways are scenic too


def _metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distance in metres between two (lon, lat) points; exact enough within a city."""
    return math.hypot((a[0] - b[0]) * M_LON, (a[1] - b[1]) * M_LAT)


def _length(line: list) -> float:
    """Length of a line of (lon, lat) points in metres."""
    return sum(_metres(line[i], line[i + 1]) for i in range(len(line) - 1))


def way_kind(use: str | None = None, bikeway: dict | None = None) -> str:
    """Classifies a street block (by its use) or a bike route segment.

    Args:
        use: The block's use, as in citydata.parse_streets.
        bikeway: A segment as in citydata.parse_bikeways.

    Returns:
        One of KINDS.
    """
    if bikeway is not None:
        if bikeway["aaa"]:
            return ALL_AGES
        if bikeway["type"] == "Shared Lanes" and bikeway.get("segment") in BUSY_SEGMENTS:
            return BUSY
        return BIKE_ROUTE
    return BUSY if use in BUSY_USES else QUIET


def place_name(street: str, route: str = "", off_street: bool = False) -> str:
    """Turns a block ("2500 CAMBIE ST") or a bike route segment into a name to show ("Cambie St").

    Args:
        street: The block or street name.
        route: The bike route's name, for segments.
        off_street: Whether the segment is an off-street path.

    Returns:
        A readable name, or "" when there is none.
    """
    if off_street or street in ("", "Off Street"):
        return f"{route} path" if route else ("Off-street path" if off_street else "")
    words = []
    for word in re.sub(r"^[0-9][0-9-]* ", "", street.strip()).split():
        upper = word.upper()
        words.append("Ave" if upper == "AV" else upper if upper in COMPASS else word.capitalize())
    # "10Th" -> "10th"
    return re.sub(r"(\d)(St|Nd|Rd|Th)\b", lambda match: match.group(1) + match.group(2).lower(), " ".join(words))


@dataclass
class Way:
    """One street block or bike route segment between two corners."""

    u: int
    v: int
    line: list[tuple[float, float]]
    length: float
    kind: str
    name: str  # as place_name gives it
    one_way: bool  # a one-way street without a bike route
    off_street: bool
    scenic: bool = False  # along the water, a greenway, an off-street path or a park
    trees: tuple[int, ...] = ()  # indices into Network.tree_genus
    sights: tuple[int, ...] = ()  # indices into Network.sights


@dataclass
class Network:
    """Corners (nodes) and the ways between them, with the trees and sights near each way."""

    nodes: list[tuple[float, float]]
    ways: list[Way]
    tree_genus: list[str]
    sights: pd.DataFrame
    adjacency: list[list[tuple[int, int]]] = field(default_factory=list)  # node -> (other node, way)
    main: np.ndarray = field(default_factory=lambda: np.array([], dtype=int))  # nodes of the largest part

    @cached_property
    def _main_xy(self) -> np.ndarray:
        points = np.array([self.nodes[i] for i in self.main]).reshape(-1, 2)
        return points * [M_LON, M_LAT]

    def reach(self, lon: float, lat: float) -> tuple[int, float] | None:
        """Returns the nearest connected corner and its distance in metres, or None beyond STATION_REACH_M."""
        if not len(self.main):
            return None
        gaps = np.hypot(*(self._main_xy - [lon * M_LON, lat * M_LAT]).T)
        nearest = int(gaps.argmin())
        return (int(self.main[nearest]), float(gaps[nearest])) if gaps[nearest] <= STATION_REACH_M else None


class _Grid:
    """Finds points within a radius quickly by bucketing them in square cells."""

    def __init__(self, points: list[tuple[float, float]], radius_m: float):
        self.radius = radius_m
        self.points = points
        self.cells: dict[tuple[int, int], list[int]] = {}
        for index, point in enumerate(points):
            self.cells.setdefault(self._cell(point), []).append(index)

    def add(self, point: tuple[float, float]) -> int:
        """Adds a point and returns its index."""
        self.points.append(point)
        self.cells.setdefault(self._cell(point), []).append(len(self.points) - 1)
        return len(self.points) - 1

    def _cell(self, point: tuple[float, float]) -> tuple[int, int]:
        return int(point[0] * M_LON // self.radius), int(point[1] * M_LAT // self.radius)

    def near(self, point: tuple[float, float]) -> list[int]:
        cx, cy = self._cell(point)
        return [
            index
            for dx in (-1, 0, 1) for dy in (-1, 0, 1)
            for index in self.cells.get((cx + dx, cy + dy), ())
            if _metres(self.points[index], point) <= self.radius
        ]


def _samples(line: list[tuple[float, float]], step_m: float = SAMPLE_M) -> list[tuple[float, float]]:
    """Returns points along a line about every step_m, ends included."""
    points = [line[0]]
    for a, b in zip(line, line[1:]):
        parts = max(1, math.ceil(_metres(a, b) / step_m))
        points += [(a[0] + (b[0] - a[0]) * k / parts, a[1] + (b[1] - a[1]) * k / parts) for k in range(1, parts + 1)]
    return points


def build_network(
    streets: list[dict], bikeways: list[dict], trees: pd.DataFrame, sights: pd.DataFrame
) -> Network:
    """Builds the routing network.

    Args:
        streets: Street blocks as in citydata.parse_streets.
        bikeways: Bike route segments as in citydata.parse_bikeways.
        trees: Allergy trees with genus, lat and lon.
        sights: Sights with kind, name, detail, lat and lon.

    Returns:
        The network, with each way's nearby trees and sights.
    """
    nodes: list[tuple[float, float]] = []
    corners = _Grid(nodes, SNAP_M)

    def corner(point: tuple[float, float]) -> int:
        found = corners.near(point)
        if found:
            return min(found, key=lambda i: _metres(nodes[i], point))
        return corners.add(point)

    ways: list[Way] = []
    items = [
        (block["line"], way_kind(use=block["use"]), place_name(block["street"]), block["one_way"], False, False)
        for block in streets
    ]
    for segment in bikeways:
        off_street = segment.get("segment") == "Off-street"
        route = segment.get("route", "")
        name = place_name(segment["street"], route, off_street)
        scenic = off_street or route in SCENIC_ROUTES or "Greenway" in route
        items.append((segment["line"], way_kind(bikeway=segment), name, False, off_street, scenic))
    for line, kind, name, one_way, off_street, scenic in items:
        line = [tuple(point) for point in line]
        u, v = corner(line[0]), corner(line[-1])
        if u != v:
            ways.append(Way(u, v, line, _length(line), kind, name, one_way, off_street, scenic))

    adjacency: list[list[tuple[int, int]]] = [[] for _ in nodes]
    for index, way in enumerate(ways):
        adjacency[way.u].append((way.v, index))
        adjacency[way.v].append((way.u, index))

    # The largest connected part; small islands (private courts, cut-off paths) are left out.
    part = [-1] * len(nodes)
    sizes = []
    for start in range(len(nodes)):
        if part[start] >= 0:
            continue
        part[start], stack, size = len(sizes), [start], 0
        while stack:
            node = stack.pop()
            size += 1
            for other, _ in adjacency[node]:
                if part[other] < 0:
                    part[other] = len(sizes)
                    stack.append(other)
        sizes.append(size)
    largest = int(np.argmax(sizes)) if sizes else -1
    main = np.array([node for node in range(len(nodes)) if part[node] == largest], dtype=int)

    tree_points = list(zip(trees["lon"], trees["lat"]))
    sight_points = list(zip(sights["lon"], sights["lat"]))
    tree_grid, sight_grid = _Grid(tree_points, TREE_REACH_M), _Grid(sight_points, SIGHT_REACH_M)
    sight_kinds = list(sights["kind"])
    for way in ways:
        samples = _samples(way.line)
        way.trees = tuple(sorted({i for point in samples for i in tree_grid.near(point)}))
        way.sights = tuple(sorted({i for point in samples[::5] + [samples[-1]] for i in sight_grid.near(point)}))
        way.scenic = way.scenic or any(sight_kinds[i] == PARK for i in way.sights)

    return Network(
        nodes, ways, list(trees["genus"]), sights.reset_index(drop=True), adjacency, main
    )


def costs(network: Network, profile: str, in_flower: list[str]) -> list[float]:
    """Returns the cost of riding each way of the network for one profile.

    Args:
        network: Output of build_network.
        profile: One of PROFILES.
        in_flower: Genera in flower now, for LOW_POLLEN.

    Returns:
        One cost per way, in metres of easy riding.
    """
    if profile == DIRECT:
        return [way.length for way in network.ways]
    flowering = set(in_flower)
    result = []
    for way in network.ways:
        cost = way.length * CALM_COST[way.kind] * (ONE_WAY_COST if way.one_way else 1.0)
        if profile == LOW_POLLEN:
            cost += TREE_COST_M * sum(network.tree_genus[i] in flowering for i in way.trees)
        elif profile == SCENIC and way.scenic:
            cost *= SCENIC_FACTOR
        result.append(cost)
    return result


def cheapest(network: Network, start: int, end: int, cost: list[float]) -> list[tuple[int, bool]] | None:
    """Finds the cheapest path between two corners (Dijkstra).

    Returns:
        The ways in riding order, each with True when ridden from u to v; None
        when the corners are not connected.
    """
    best = {start: 0.0}
    previous: dict[int, tuple[int, int]] = {}
    queue = [(0.0, start)]
    while queue:
        spent, node = heapq.heappop(queue)
        if node == end:
            break
        if spent > best[node]:
            continue
        for other, way in network.adjacency[node]:
            total = spent + cost[way]
            if total < best.get(other, math.inf):
                best[other] = total
                previous[other] = (node, way)
                heapq.heappush(queue, (total, other))
    if end not in best:
        return None
    path = []
    node = end
    while node != start:
        before, way = previous[node]
        path.append((way, network.ways[way].u == before))
        node = before
    return path[::-1]


@dataclass
class Route:
    """One planned route and what it is like."""

    profiles: list[str]
    ways: list[int]
    line: list[tuple[float, float]]
    length: float  # metres
    metres: dict[str, float]  # by kind
    one_way: float  # metres on one-way streets without a bike route
    trees: dict[str, int]  # trees in flower along it, by genus
    sights: list[int]  # indices into Network.sights

    @property
    def minutes(self) -> float:
        return self.length / (SPEED_KMH * 1000 / 60)

    def share(self, kind: str) -> float:
        """Fraction of the route on one kind of way."""
        return self.metres.get(kind, 0.0) / self.length if self.length else 0.0


def describe(
    network: Network, path: list[tuple[int, bool]], start: tuple[float, float], end: tuple[float, float],
    in_flower: list[str], profiles: list[str],
) -> Route:
    """Measures a path and turns it into a Route, from the start point to the end point."""
    line = [start]
    metres = dict.fromkeys(KINDS, 0.0)
    one_way = 0.0
    trees: set[int] = set()
    sights: set[int] = set()
    for index, forward in path:
        way = network.ways[index]
        line += way.line if forward else way.line[::-1]
        metres[way.kind] += way.length
        one_way += way.length if way.one_way else 0.0
        trees.update(way.trees)
        sights.update(way.sights)
    line.append(end)
    # The short links between the stations and the network count as quiet.
    first = network.ways[path[0][0]] if path else None
    links = _metres(start, line[1]) + _metres(line[-2], end) if first else _metres(start, end)
    metres[QUIET] += links
    flowering = set(in_flower)
    by_genus: dict[str, int] = {}
    for tree in trees:
        genus = network.tree_genus[tree]
        if genus in flowering:
            by_genus[genus] = by_genus.get(genus, 0) + 1
    return Route(
        profiles, [index for index, _ in path], line, sum(metres.values()), metres, one_way, by_genus, sorted(sights)
    )


def via(network: Network, route: Route, count: int = 4) -> list[str]:
    """Names the longest stretches of a route, in riding order.

    Args:
        network: Output of build_network.
        route: A planned route.
        count: How many names to give at most.

    Returns:
        Up to count names, such as ["Ontario St", "Seaside path", "Adanac St"].
    """
    stretches: list[list] = []  # [name, metres]
    for index in route.ways:
        way = network.ways[index]
        if stretches and stretches[-1][0] == way.name:
            stretches[-1][1] += way.length
        else:
            stretches.append([way.name, way.length])
    lengths: dict[str, float] = {}
    for name, metres in stretches:
        if name:
            lengths[name] = max(lengths.get(name, 0.0), metres)
    longest = set(sorted(lengths, key=lengths.get, reverse=True)[:count])
    seen: list[str] = []
    for name, _ in stretches:
        if name in longest and name not in seen:
            seen.append(name)
    return seen


def plan(
    network: Network, start: tuple[float, float], end: tuple[float, float], in_flower: list[str],
) -> list[Route]:
    """Plans a ride from one point to another in every profile.

    Args:
        network: Output of build_network.
        start: (lon, lat) of the first station.
        end: (lon, lat) of the second station.
        in_flower: Genera in flower now; without any, LOW_POLLEN is skipped.

    Returns:
        The distinct routes in PROFILES order, each listing every profile that
        chose it; empty when either point is beyond STATION_REACH_M.
    """
    first, last = network.reach(*start), network.reach(*end)
    if first is None or last is None:
        return []
    routes: dict[tuple[int, ...], Route] = {}
    for profile in PROFILES:
        if profile == LOW_POLLEN and not in_flower:
            continue
        path = cheapest(network, first[0], last[0], costs(network, profile, in_flower))
        if path is None:
            continue
        key = tuple(index for index, _ in path)
        if key in routes:
            routes[key].profiles.append(profile)
        else:
            routes[key] = describe(network, path, start, end, in_flower, [profile])
    return list(routes.values())
