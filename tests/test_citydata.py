"""Tests for reading the City of Vancouver datasets."""

from mobi import citydata


def test_parse_trees_keeps_located_allergy_trees_only():
    records = [
        {"genus_name": "BETULA", "geo_point_2d": {"lat": 49.2812345, "lon": -123.1212345}},
        {"genus_name": "ACER", "geo_point_2d": {"lat": 49.28, "lon": -123.12}},  # maple: not counted
        {"genus_name": "ALNUS", "geo_point_2d": None},  # no location
    ]

    trees = citydata.parse_trees(records)

    assert trees.to_dict("records") == [{"genus": "BETULA", "lat": 49.28123, "lon": -123.12123}]


def test_the_shipped_trees_file_is_readable():
    assert len(citydata.allergy_trees()) > 10_000
