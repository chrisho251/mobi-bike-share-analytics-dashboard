"""Tests for lost-fare estimates and the weather-based day plan."""

import pandas as pd
import pytest

from mobi import features, planning, queries

TZ = "America/Vancouver"


def test_station_losses_prices_empty_hours_at_the_pickup_rate():
    times = pd.date_range("2026-11-02 08:00", periods=6, freq="10min")
    status = pd.DataFrame(
        {
            "station_id": ["a"] * 6 + ["b"] * 6,
            "snapshot_time": list(times) * 2,
            # a: 4 snapshots with bikes, then 2 empty. b: never empty, full twice.
            "num_bikes": [4, 3, 2, 1, 0, 0, 5, 5, 6, 6, 10, 10],
            "num_docks": [6, 7, 8, 9, 10, 10, 5, 5, 4, 4, 0, 0],
        }
    )
    riders = pd.DataFrame({"station_id": ["a"] * 4 + ["b"], "change": [-1, -1, -1, -1, 1]})
    step = planning.step_hours(status["snapshot_time"])
    table = planning.station_losses(status, riders, step).set_index("station_id")

    assert step == pytest.approx(1 / 6)
    # a: 4 pickups in 4 snapshots with bikes (40 min) = 6 per hour; empty 20 min.
    assert table.loc["a", "pickups_per_hour"] == pytest.approx(6.0)
    assert table.loc["a", "empty_hours"] == pytest.approx(1 / 3)
    assert table.loc["a", "lost_fares"] == pytest.approx(2 * planning.FARE_CAD)
    assert table.loc["b", "lost_fares"] == 0
    assert table.loc["b", "full_hours"] == pytest.approx(1 / 3)
    assert table.index[0] == "a"


def _activity(rain_midday: float) -> pd.DataFrame:
    rows = [{"local_hour": h, "weather": "Dry", "activity": 1.0} for h in range(24)]
    rows += [{"local_hour": h, "weather": "Rain", "activity": rain_midday} for h in (11, 12, 13)]
    rows += [{"local_hour": 8, "weather": "Rain", "activity": 1.1}]
    return pd.DataFrame(rows)


def test_rain_effects_needs_enough_rainy_hours():
    effects = planning.rain_effects(_activity(0.6)).set_index("window")

    assert effects.loc["Midday", "change"] == pytest.approx(-40)
    assert effects.loc["Midday", "rain_hours"] == 3
    # One rainy hour is too few to measure.
    assert pd.isna(effects.loc["Morning commute", "change"])


def _forecast(rain_hours: list[int], day: str = "2026-11-04") -> pd.DataFrame:
    local = pd.date_range(day, periods=24, freq="h", tz=TZ)
    return pd.DataFrame(
        {
            "time": local.tz_convert("UTC").tz_localize(None),
            "precipitation": [1.5 if t.hour in rain_hours else 0.0 for t in local],
            "wind_speed": 10.0,
        }
    )


def test_day_weather_selects_the_local_day():
    weather = pd.concat([_forecast([]), _forecast([], "2026-11-05")])
    hours = planning.day_weather(weather, pd.Timestamp("2026-11-04"), TZ)

    assert hours["hour"].tolist() == list(range(24))


def test_rainy_midday_moves_a_van_to_maintenance():
    effects = planning.rain_effects(_activity(0.6))
    hours = planning.day_weather(_forecast([11, 12, 13, 14]), pd.Timestamp("2026-11-04"), TZ)
    headline, lines = planning.tomorrow_plan(hours, effects, pd.Timestamp("2026-11-04"))
    expected = planning.expected_riding(hours, effects)

    assert "rain 11:00 to 15:00" in headline
    assert any("about 40 % less riding at midday" in line for line in lines)
    assert any("Lower the priority" in line for line in lines)
    assert expected[12] == pytest.approx(60)
    assert expected[9] == 100


def test_dry_weekend_plans_a_leisure_run():
    effects = planning.rain_effects(_activity(0.6))
    saturday = pd.Timestamp("2026-11-07")
    hours = planning.day_weather(_forecast([], "2026-11-07"), saturday, TZ)
    headline, lines = planning.tomorrow_plan(hours, effects, saturday)

    assert headline.endswith("dry")
    assert any("weekend" in line for line in lines)


def test_no_forecast_says_so():
    headline, _ = planning.tomorrow_plan(planning.day_weather(pd.DataFrame(), pd.Timestamp("2026-11-04"), TZ),
                                         pd.DataFrame(columns=["window", "change"]), pd.Timestamp("2026-11-04"))
    assert "no forecast" in headline


def test_station_losses_query_reads_the_network(network):
    table = queries.station_losses(7)

    assert len(table) == 20
    assert {"name", "area", "lost_fares"} <= set(table.columns)
    assert (table["lost_fares"] >= 0).all()


def test_out_of_service_snapshots_are_neither_empty_nor_full():
    status = pd.DataFrame(
        {"station_id": ["a"] * 3, "snapshot_time": pd.date_range("2026-11-02", periods=3, freq="10min"),
         "num_bikes": [0, 0, 2], "num_docks": [0, 5, 3]}
    )
    riders = pd.DataFrame({"station_id": ["a"], "change": [-1]})
    row = planning.station_losses(status, riders, 1 / 6).iloc[0]

    assert row["empty_hours"] == pytest.approx(1 / 6)
    assert row["full_hours"] == 0


def test_night_rain_is_left_out_of_the_plan():
    effects = planning.rain_effects(_activity(0.6))
    hours = planning.day_weather(_forecast([1, 2, 3]), pd.Timestamp("2026-11-04"), TZ)
    headline, _ = planning.tomorrow_plan(hours, effects, pd.Timestamp("2026-11-04"))

    assert headline.endswith("dry")


def _raw_status() -> pd.DataFrame:
    """Every snapshot with area and local hour, read row by row as a reference."""
    frame = features.load_status().merge(features.load_stations()[["station_id", "area", "capacity"]], on="station_id")
    frame["local_hour"] = queries.to_local(frame["snapshot_time"]).dt.hour
    return frame


def test_database_aggregates_match_a_row_by_row_computation(network):
    raw = _raw_status()

    fill = queries.fill_by_area_hour.__wrapped__(7)
    expected = (raw["num_bikes"] / raw["capacity"] * 100).groupby([raw["area"], raw["local_hour"]]).mean().unstack()
    pd.testing.assert_frame_equal(fill, expected, check_names=False, check_dtype=False)

    activity = queries.activity_by_hour.__wrapped__(7)
    raw = raw.sort_values(["station_id", "snapshot_time"])
    raw["change"] = raw.groupby("station_id")["num_bikes"].diff().abs()
    expected = raw.dropna(subset=["change"]).groupby("local_hour")["change"].mean()
    # The fixture's weather is dry, so every hour is a dry hour.
    assert set(activity["weather"]) == {"Dry"}
    pd.testing.assert_series_equal(
        activity.set_index("local_hour")["activity"], expected, check_names=False, check_index_type=False
    )
