"""Tests for planning rides on a small made-up street grid."""

import pandas as pd
import pytest

from mobi import citydata, routes

LON, LAT = -123.1, 49.26
STEP_LON, STEP_LAT = 0.001, 0.0003  # about 73 m and 33 m


def at(x: float, y: float) -> list[float]:
    """A grid point as [lon, lat]."""
    return [round(LON + x * STEP_LON, 6), round(LAT + y * STEP_LAT, 6)]


def street(a, b, use="Residential", name="100 MAIN ST", one_way=False):
    return {"use": use, "street": name, "one_way": one_way, "line": [at(*a), at(*b)]}


def bikeway(a, b, aaa=True, kind="Protected Bike Lanes", segment="Residential", route="Seaside", street="Off Street"):
    return {"type": kind, "aaa": aaa, "route": route, "street": street, "segment": segment, "one_way": False,
            "line": [at(*a), at(*b)]}


NO_TREES = pd.DataFrame(columns=["genus", "lat", "lon"])
NO_SIGHTS = pd.DataFrame(columns=["kind", "name", "detail", "lat", "lon"])

# A to B: straight along an arterial, or round by a quiet street, an all-ages
# path and another quiet street.
A, B = (0, 0), (2, 0)
STREETS = [
    street((0, 0), (1, 0), "Arterial", "100 W BROADWAY"),
    street((1, 0), (2, 0), "Arterial", "200 W BROADWAY"),
    street((0, 0), (0, 1), name="100 E 1ST AV"),
    street((2, 1), (2, 0), name="200 E 1ST AV"),
]
# Its ends are a few metres off the street corners; they still meet.
PATH = [bikeway((0, 1.05), (2, 1.05), segment="Off-street")]


def network(trees=NO_TREES, sights=NO_SIGHTS, streets=STREETS, bikeways=PATH):
    return routes.build_network(streets, bikeways, trees, sights)


def point(xy) -> tuple[float, float]:
    return tuple(at(*xy))


def test_way_kind_sorts_streets_and_bike_routes():
    assert routes.way_kind(use="Residential") == routes.QUIET
    assert routes.way_kind(use="Arterial") == routes.BUSY
    assert routes.way_kind(use="Other road") == routes.BUSY
    assert routes.way_kind(bikeway=bikeway(A, B)) == routes.ALL_AGES
    assert routes.way_kind(bikeway=bikeway(A, B, aaa=False, kind="Painted Lanes")) == routes.BIKE_ROUTE
    shared = bikeway(A, B, aaa=False, kind="Shared Lanes", segment="Arterial")
    assert routes.way_kind(bikeway=shared) == routes.BUSY


@pytest.mark.parametrize(("street", "route", "off_street", "expected"), [
    ("2500 CAMBIE ST", "", False, "Cambie St"),
    ("1000-1100 W 43RD AV", "", False, "W 43rd Ave"),
    ("SW MARINE DRIVE", "", False, "SW Marine Drive"),
    ("W 10th Ave", "10th Ave", False, "W 10th Ave"),
    ("Off Street", "Seaside", True, "Seaside path"),
    ("", "", False, ""),
])
def test_place_name(street, route, off_street, expected):
    assert routes.place_name(street, route, off_street) == expected


def test_ends_a_few_metres_apart_meet_at_one_corner():
    net = network()

    assert len(net.nodes) == 5  # the five street corners, none extra for the path
    assert len(net.main) == len(net.nodes)


def test_direct_route_takes_the_arterial_and_the_calm_one_goes_round():
    found = routes.plan(network(), point(A), point(B), [])

    calm, direct = found
    assert calm.profiles == [routes.CALM, routes.SCENIC]
    assert direct.profiles == [routes.DIRECT]
    assert direct.share(routes.BUSY) == pytest.approx(1.0, abs=0.01)
    assert calm.share(routes.BUSY) == 0
    assert calm.share(routes.ALL_AGES) > 0.5
    assert direct.length < calm.length
    assert direct.minutes == pytest.approx(direct.length / 250)  # 15 km/h is 250 m a minute
    assert routes.via(network(), calm) == ["E 1st Ave", "Seaside path"]


def test_low_pollen_route_avoids_trees_in_flower():
    birches = pd.DataFrame({
        "genus": ["BETULA"] * 10,
        "lat": [at(1, 1.05)[1]] * 10,
        "lon": [at(0.5 + i / 10, 1)[0] for i in range(10)],
    })
    net = network(trees=birches)

    in_season = {tuple(route.profiles): route for route in routes.plan(net, point(A), point(B), ["BETULA"])}
    out_of_season = routes.plan(net, point(A), point(B), [])

    assert set(in_season) == {(routes.CALM, routes.SCENIC), (routes.DIRECT, routes.LOW_POLLEN)}
    assert in_season[(routes.CALM, routes.SCENIC)].trees == {"BETULA": 10}
    assert in_season[(routes.DIRECT, routes.LOW_POLLEN)].trees == {}
    assert all(routes.LOW_POLLEN not in route.profiles for route in out_of_season)


def test_trees_not_in_flower_are_not_counted():
    oaks = pd.DataFrame({"genus": ["QUERCUS"], "lat": [at(1, 1)[1]], "lon": [at(1, 1)[0]]})

    found = routes.plan(network(trees=oaks), point(A), point(B), ["BETULA"])

    assert all(route.trees == {} for route in found)


def test_sights_near_a_route_are_listed_and_parks_make_a_way_scenic():
    sights = pd.DataFrame({
        "kind": [citydata.PARK], "name": ["Little Park"], "detail": ["Park"],
        "lat": [at(1, 0)[1]], "lon": [at(1, 0)[0]],
    })
    net = network(sights=sights)

    direct = next(route for route in routes.plan(net, point(A), point(B), []) if routes.DIRECT in route.profiles)

    assert direct.sights == [0]
    assert all(way.scenic for way in net.ways if way.name == "W Broadway")


def test_one_way_streets_are_counted_and_avoided_on_calm_routes():
    one_way = [street((0, 0), (1, 0), "Residential", one_way=True), street((1, 0), (2, 0), "Residential")]
    # 93 m round the block costs less than 73 m one way: 93 x 1.3 against 73 x 1.3 x 1.5.
    detour = [street((0, 0), (0, 0.3)), street((0, 0.3), (1, 0.3)), street((1, 0.3), (1, 0))]

    found = routes.plan(network(streets=one_way + detour, bikeways=[]), point(A), point(B), [])

    calm = next(route for route in found if routes.CALM in route.profiles)
    direct = next(route for route in found if routes.DIRECT in route.profiles)
    assert direct.one_way == pytest.approx(73, abs=2)
    assert calm.one_way == 0


def test_a_station_far_from_every_street_cannot_be_routed():
    far = (LON + 0.05, LAT)  # about 3.6 km east

    assert routes.plan(network(), far, point(B), []) == []
    assert network().reach(*far) is None
