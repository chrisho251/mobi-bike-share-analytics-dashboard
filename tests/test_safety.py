"""Tests for the riding-safety warnings."""

from datetime import datetime

import pandas as pd
import pytest

from mobi import safety

NOW = datetime(2026, 12, 6, 21, 20)
CALM = {
    "temperature": 8.0, "feels_like": 6.0, "precipitation": 0.0, "snowfall": 0.0, "code": 3,
    "wind": 10.0, "gusts": 15.0, "visibility": 20000.0, "is_day": 1,
}


def _hour(**changes) -> pd.Series:
    values = {**CALM, **changes}
    return pd.Series({**values, "dark": values["is_day"] == 0})


def _titles(found) -> list[str]:
    return [alert.title for alert in found]


def _weather(area: str, hours: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(
        [{"area": area, "time": pd.Timestamp(time), **CALM, **changes} for time, changes in hours]
    )


def test_parse_forecast_names_each_location_by_area():
    location = {
        "hourly": {
            "time": ["2026-12-06T22:00"], "temperature_2m": [8.0], "apparent_temperature": [6.0],
            "precipitation": [0.5], "snowfall": [0.0], "weather_code": [61], "wind_speed_10m": [9.0],
            "wind_gusts_10m": [20.0], "visibility": [9000.0], "is_day": [1],
        }
    }

    frame = safety.parse_forecast([location, location], ["Downtown", "Kitsilano"])

    assert frame["area"].tolist() == ["Downtown", "Kitsilano"]
    assert frame.loc[0, "time"] == pd.Timestamp("2026-12-06 22:00")
    assert frame.loc[0, ["precipitation", "code", "gusts"]].tolist() == [0.5, 61, 20.0]


def test_calm_weather_is_good_to_ride():
    found = safety.alerts(_hour())

    assert _titles(found) == ["Good riding weather"]
    assert safety.worst_level(found) == safety.GOOD


@pytest.mark.parametrize(
    "changes, title, level",
    [
        ({"precipitation": 0.5, "code": 61}, "Rain", safety.CAUTION),
        ({"precipitation": 6.0, "code": 65}, "Heavy rain", safety.CAUTION),
        ({"snowfall": 0.3, "code": 71, "temperature": 0.0}, "Snow", safety.CAUTION),
        ({"snowfall": 2.0, "code": 75, "temperature": -1.0}, "Snow", safety.DANGER),
        ({"temperature": 0.5}, "Ice possible", safety.CAUTION),
        ({"code": 66, "precipitation": 1.0, "temperature": 0.0}, "Freezing rain", safety.DANGER),
        ({"gusts": 45.0}, "Windy", safety.CAUTION),
        ({"gusts": 70.0}, "Very strong wind", safety.DANGER),
        ({"code": 45, "visibility": 400.0}, "Fog", safety.CAUTION),
        ({"code": 95, "precipitation": 3.0}, "Thunderstorm", safety.DANGER),
    ],
)
def test_each_hazard_gets_its_warning(changes, title, level):
    found = safety.alerts(_hour(**changes))

    assert title in _titles(found)
    assert "Good riding weather" not in _titles(found)
    assert safety.worst_level(found) == level
    assert found[0].level == level  # the worst warning comes first


def test_snow_and_freezing_rain_are_not_also_called_rain():
    assert "Rain" not in _titles(safety.alerts(_hour(snowfall=0.5, code=73, precipitation=0.8, temperature=0.0)))
    assert "Rain" not in _titles(safety.alerts(_hour(code=67, precipitation=2.0, temperature=0.0)))


def test_darkness_adds_a_lights_tip_without_raising_the_level():
    found = safety.alerts(_hour(is_day=0))

    assert _titles(found) == ["Good riding weather", "Dark"]
    assert safety.worst_level(found) == safety.INFO


def test_next_hour_keeps_the_worse_of_the_two_hours_it_overlaps():
    weather = _weather("Downtown", [
        ("2026-12-06 21:00", {"precipitation": 9.0}),  # already over at 21:20
        ("2026-12-06 22:00", {"gusts": 45.0}),
        ("2026-12-06 23:00", {"precipitation": 1.0, "code": 61, "is_day": 0}),
        ("2026-12-07 00:00", {"code": 95}),  # more than an hour away
    ])

    hour = safety.next_hour(weather, NOW).iloc[0]

    assert (hour["precipitation"], hour["gusts"], hour["code"], hour["dark"]) == (1.0, 45.0, 61, True)


def test_headline_names_the_areas_with_the_worst_level():
    weather = pd.concat([
        _weather("Kitsilano", [("2026-12-06 22:00", {"precipitation": 1.0, "code": 61})]),
        _weather("East Van", [("2026-12-06 22:00", {"precipitation": 1.0, "code": 61})]),
        _weather("Downtown", [("2026-12-06 22:00", {})]),
    ])

    level, sentence = safety.headline(safety.area_outlook(weather, NOW))

    assert level == safety.CAUTION
    assert sentence.startswith("Rain in East Van and Kitsilano in the next hour.")


def test_hourly_outlook_rates_each_hour_by_the_worst_area():
    weather = pd.concat([
        _weather("Kitsilano", [("2026-12-06 22:00", {}), ("2026-12-06 23:00", {"gusts": 65.0})]),
        _weather("Downtown", [("2026-12-06 22:00", {"code": 61, "precipitation": 0.5}), ("2026-12-06 23:00", {})]),
    ])

    every_area = safety.hourly_outlook(weather, NOW)
    kitsilano = safety.hourly_outlook(weather, NOW, "Kitsilano")

    assert every_area["level"].tolist() == [safety.CAUTION, safety.DANGER]
    assert kitsilano["level"].tolist() == [safety.GOOD, safety.DANGER]


def test_dashboard_cards_put_the_worst_area_first():
    pytest.importorskip("gradio")
    from mobi import app

    weather = pd.concat([
        _weather("Downtown", [("2026-12-06 22:00", {})]),
        _weather("Kitsilano", [("2026-12-06 22:00", {"gusts": 70.0})]),
    ])

    cards = app.area_cards(safety.area_outlook(weather, NOW), app.ALL_AREAS)

    assert cards.index("Kitsilano") < cards.index("Downtown")
    assert "Avoid riding if you can" in cards


@pytest.mark.parametrize(
    "pm25, index", [(0.0, 1), (4.9, 1), (10.0, 1), (10.1, 2), (35.0, 4), (70.0, 7), (100.0, 10), (100.5, 11)]
)
def test_aqhi_plus_is_pm25_divided_by_ten_rounded_up(pm25, index):
    assert safety.aqhi_plus(pm25) == index


def test_unknown_pm25_has_no_index_and_no_warning():
    assert safety.aqhi_plus(None) is None
    assert safety.aqhi_plus(float("nan")) is None
    assert _titles(safety.alerts(_hour(pm2_5=float("nan")))) == ["Good riding weather"]


@pytest.mark.parametrize(
    "pm25, title, level",
    [
        (35.0, "Moderate air", safety.INFO),
        (65.0, "Poor air", safety.CAUTION),
        (150.0, "Very poor air", safety.DANGER),
    ],
)
def test_air_quality_gets_its_warning(pm25, title, level):
    found = safety.alerts(_hour(pm2_5=pm25))

    assert title in _titles(found)
    assert safety.worst_level(found) == level


def test_clean_air_adds_no_warning():
    assert _titles(safety.alerts(_hour(pm2_5=12.0))) == ["Good riding weather"]


def test_add_air_joins_pm25_by_area_and_hour():
    weather = pd.concat([
        _weather("Downtown", [("2026-12-06 22:00", {}), ("2026-12-06 23:00", {})]),
        _weather("Kitsilano", [("2026-12-06 22:00", {})]),
    ])
    payload = [
        {"hourly": {"time": ["2026-12-06T22:00", "2026-12-06T23:00"], "pm2_5": [5.0, 80.0]}},
        {"hourly": {"time": ["2026-12-06T22:00"], "pm2_5": [None]}},
    ]

    joined = safety.add_air(weather, safety.parse_air(payload, ["Downtown", "Kitsilano"]))

    assert joined["pm2_5"].tolist()[:2] == [5.0, 80.0]
    assert pd.isna(joined["pm2_5"].iloc[2])


def test_without_air_quality_the_weather_warnings_still_work():
    weather = _weather("Downtown", [("2026-12-06 22:00", {"precipitation": 1.0, "code": 61})])

    outlook = safety.area_outlook(safety.add_air(weather, pd.DataFrame()), NOW)

    assert outlook.loc[0, "level"] == safety.CAUTION
    assert pd.isna(outlook.loc[0, "pm2_5"])


def test_next_hour_keeps_the_worse_air_of_the_two_hours():
    weather = _weather("Downtown", [
        ("2026-12-06 22:00", {"pm2_5": 8.0}),
        ("2026-12-06 23:00", {"pm2_5": 75.0}),
    ])

    assert safety.next_hour(weather, NOW).loc[0, "pm2_5"] == 75.0
