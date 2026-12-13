"""Tests for the hay fever calendar and the tree counts near stations."""

import pandas as pd

from mobi import allergy

# About 0.0009 degrees of latitude is 100 m.
STATIONS = pd.DataFrame({"station_id": ["a", "b"], "lat": [49.28, 49.30], "lon": [-123.12, -123.12]})


def test_december_has_no_allergy_trees_in_flower():
    assert allergy.in_flower(12) == []


def test_the_season_runs_hazel_then_alder_then_birch_then_oak():
    assert allergy.in_flower(1) == ["CORYLUS"]
    assert "ALNUS" in allergy.in_flower(2)
    assert "BETULA" in allergy.in_flower(4)
    assert allergy.in_flower(6) == ["QUERCUS"]


def test_coming_up_lists_the_next_starts_and_wraps_into_next_year():
    assert allergy.coming_up(12) == [(1, ["CORYLUS"]), (2, ["ALNUS", "THUJA"])]
    assert allergy.coming_up(6, count=1) == [(1, ["CORYLUS"])]


def test_map_counts_every_allergy_tree_out_of_season():
    assert allergy.map_genera(4) == (allergy.in_flower(4), True)
    assert allergy.map_genera(11) == (list(allergy.POLLEN_TREES), False)


def test_names_reads_like_a_sentence():
    assert allergy.names(["ALNUS"]) == "alder"
    assert allergy.names(["ALNUS", "BETULA", "QUERCUS"]) == "alder, birch and oak"


def test_trees_near_counts_only_the_genera_asked_within_the_radius():
    trees = pd.DataFrame({
        "genus": ["BETULA", "BETULA", "QUERCUS", "BETULA"],
        "lat": [49.2801, 49.2815, 49.2801, 49.2830],  # about 10 m, 170 m, 10 m and 330 m from "a"
        "lon": [-123.12, -123.12, -123.12, -123.12],
    })

    counts = allergy.trees_near(STATIONS, trees, ["BETULA"]).set_index("station_id")

    assert counts.loc["a", "BETULA"] == 2
    assert counts.loc["a", "total"] == 2
    assert counts.loc["b", "total"] == 0


def test_trees_near_works_without_trees():
    counts = allergy.trees_near(STATIONS, pd.DataFrame(columns=["genus", "lat", "lon"]), ["ALNUS"])

    assert counts["total"].tolist() == [0, 0]


def test_band_sorts_counts_into_the_map_legend():
    assert [allergy.band(n) for n in (0, 1, 9, 10, 29, 30, 200)] == [
        "None nearby", "1–9 trees", "1–9 trees", "10–29 trees", "10–29 trees", "30 or more trees", "30 or more trees",
    ]


def test_hay_fever_card_names_the_next_trees_out_of_season():
    import pytest

    pytest.importorskip("gradio")
    from mobi import app

    stations = STATIONS.assign(name=["Near the birch", "Far away"], area="Downtown")
    trees = pd.DataFrame({"genus": ["BETULA"], "lat": [49.2801], "lon": [-123.12]})
    hay = stations.merge(allergy.trees_near(stations, trees, list(allergy.POLLEN_TREES)), on="station_id")
    hay["trees"] = ["1 birch", "none"]

    card = app.hay_fever_card(hay, list(allergy.POLLEN_TREES), False, 12, app.ALL_AREAS)

    assert "No allergy trees flower in December" in card
    assert "hazel in January, then alder and cedar in February" in card
    assert "Near the birch</b>: 1 tree " in card
    assert "1 of 2 stations" in card
