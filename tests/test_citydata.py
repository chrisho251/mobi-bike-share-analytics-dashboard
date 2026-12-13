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


def test_parse_bikeways_keeps_active_lines_and_the_all_ages_flag():
    def feature(status, aaa):
        return {
            "properties": {"status": status, "aaa_network": aaa, "bikeway_type": "Protected Bike Lanes",
                           "street_name": "Hornby St"},
            "geometry": {"type": "LineString", "coordinates": [[-123.12, 49.28], [-123.121, 49.281]]},
        }

    lines = citydata.parse_bikeways([feature("Active", "YES"), feature("Temporarily Removed", "YES"), feature("Active", "NO")])

    assert [line["aaa"] for line in lines] == [True, False]
    assert lines[0]["line"] == [[-123.12, 49.28], [-123.121, 49.281]]


def test_parse_sights_keeps_art_in_place_and_venues_from_the_latest_survey():
    parks = [{"name": "Sunset Beach Park", "googlemapdest": {"lat": 49.28, "lon": -123.14}}]
    art = [
        {"title_of_work": "A-maze-ing Laughter", "type": "Sculpture", "status": "In place",
         "geo_point_2d": {"lat": 49.287, "lon": -123.142}},
        {"title_of_work": "Gone", "type": "Mural", "status": "No longer in place",
         "geo_point_2d": {"lat": 49.28, "lon": -123.1}},
    ]
    venue = {"cultural_space_name": "Museum", "type": "Museum/Gallery", "active_space": "Yes",
             "geo_point_2d": {"lat": 49.27, "lon": -123.14}}
    culture = [{**venue, "year": "2017"}, {**venue, "year": "2020"},
               {**venue, "cultural_space_name": "Studio", "type": "Studio/Rehearsal", "year": "2020"}]

    sights = citydata.parse_sights(parks, art, culture)

    assert sights[["kind", "name"]].values.tolist() == [
        [citydata.PARK, "Sunset Beach Park"], [citydata.ART, "A-maze-ing Laughter"], [citydata.CULTURE, "Museum"],
    ]


def test_the_shipped_files_are_readable():
    assert len(citydata.allergy_trees()) > 10_000
    assert len(citydata.bikeways()) > 1_000
    assert set(citydata.sights()["kind"]) == set(citydata.SIGHT_KINDS)
