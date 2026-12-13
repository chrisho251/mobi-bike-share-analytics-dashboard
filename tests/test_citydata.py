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
                           "street_name": "Hornby St", "bike_route_name": "Hornby",
                           "street_segment_type": "Arterial", "bikeway_direction": "OW"},
            "geometry": {"type": "LineString", "coordinates": [[-123.12, 49.28], [-123.121, 49.281]]},
        }

    lines = citydata.parse_bikeways([feature("Active", "YES"), feature("Temporarily Removed", "YES"), feature("Active", "NO")])

    assert [line["aaa"] for line in lines] == [True, False]
    assert lines[0]["line"] == [[-123.12, 49.28], [-123.121, 49.281]]
    assert (lines[0]["route"], lines[0]["segment"], lines[0]["one_way"]) == ("Hornby", "Arterial", True)


def test_parse_streets_marks_one_way_blocks_and_leaves_out_highways_and_closed_streets():
    def feature(coordinates, **properties):
        return {"properties": properties, "geometry": {"type": "LineString", "coordinates": coordinates}}

    seymour = [[-123.118, 49.28], [-123.119, 49.281]]
    public = [
        feature(seymour, hblock="800 SEYMOUR ST", streetuse="Arterial"),
        feature([[-123.1, 49.27], [-123.101, 49.271]], hblock="100 E 1ST AV", streetuse="Residential"),
        feature([[-123.2, 49.27], [-123.201, 49.271]], hblock="0 CLOSED ST", streetuse="Closed"),
    ]
    non_city = [
        feature([[-123.14, 49.30], [-123.141, 49.301]], streetname="STANLEY PARK DRIVE", type="Private"),
        feature([[-123.03, 49.26], [-123.031, 49.261]], streetname="TRANS CANADA HIGHWAY", type="Other Non-City"),
    ]

    blocks = citydata.parse_streets(public, non_city, [feature(seymour, hblock="800 SEYMOUR ST")])

    assert [(b["street"], b["use"], b["one_way"]) for b in blocks] == [
        ("800 SEYMOUR ST", "Arterial", True),
        ("100 E 1ST AV", "Residential", False),
        ("Stanley Park Drive", "Private road", False),
    ]


def test_simplify_drops_points_that_barely_move_a_line():
    straight = [[-123.1, 49.26], [-123.1005, 49.26000001], [-123.101, 49.26]]
    bent = [[-123.1, 49.26], [-123.1005, 49.2601], [-123.101, 49.26]]  # the middle point is 11 m off

    assert citydata._simplify(straight) == [straight[0], straight[2]]
    assert citydata._simplify(bent) == bent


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
    assert len(citydata.streets()) > 10_000
