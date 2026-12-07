"""Tests for the accuracy summaries and the queries behind them."""

from datetime import timedelta

import pandas as pd
import pytest
from conftest import START

from mobi import accuracy, db, forecast, queries


def error_rows(hours: int, model_error) -> pd.DataFrame:
    """Returns hourly error sums for two areas with 10 forecasts each.

    Args:
        hours: Number of hours.
        model_error: Function of the hour giving the model's summed error; the
            baseline's is always 10 and the corrected one equals the model's.
    """
    rows = []
    for hour in range(hours):
        for area in ("Downtown", "West End"):
            rows.append(
                {
                    "time": pd.Timestamp("2026-11-20", tz="America/Vancouver") + pd.Timedelta(hours=hour),
                    "area": area, "n": 10, "baseline": 10.0, "model": model_error(hour),
                    "corrected": model_error(hour), "actual": 50, "pred_baseline": 48.0, "pred_corrected": 49.0,
                }
            )
    return pd.DataFrame(rows)


def test_select_errors_filters_area_and_dates():
    errors = error_rows(96, lambda hour: 10.0)
    chosen = accuracy.select_errors(errors, "Downtown", accuracy.CUSTOM_PERIOD, "2026-11-21", "2026-11-22")
    assert set(chosen["area"]) == {"Downtown"}
    assert len(chosen) == 48  # both dates are included
    assert len(accuracy.select_errors(errors, accuracy.ALL_AREAS, "Last 24 hours")) == 48


def test_custom_period_without_dates_keeps_everything():
    errors = error_rows(30, lambda hour: 10.0)
    assert len(accuracy.select_errors(errors, accuracy.ALL_AREAS, accuracy.CUSTOM_PERIOD)) == len(errors)


def test_mean_errors_weighs_by_the_number_of_forecasts():
    errors = error_rows(1, lambda hour: 5.0)
    errors.loc[0, ["n", "model"]] = [30, 45.0]
    assert accuracy.mean_errors(errors)["model"] == pytest.approx(50 / 40)


def test_versus_baseline_falls_when_the_model_improves():
    trend = accuracy.versus_baseline(error_rows(72, lambda hour: 20.0 if hour < 24 else 10.0))
    assert trend["model"].iloc[0] == pytest.approx(100)
    assert trend["model"].iloc[-1] == pytest.approx(0)
    assert trend["model"].is_monotonic_decreasing


def test_first_and_last_day_need_two_days():
    assert accuracy.first_and_last_day(error_rows(30, lambda hour: 10.0)) is None
    first, last = accuracy.first_and_last_day(error_rows(72, lambda hour: 20.0 if hour < 24 else 8.0))
    assert first["model"] == pytest.approx(2.0)
    assert last["model"] == pytest.approx(0.8)


def log_forecasts(engine, end):
    """Logs 12 scored forecasts for two stations: s00 better than the baseline, s01 worse."""
    rows = []
    for step in range(12):
        target = end - timedelta(minutes=10 * step)
        for station, model in (("s00", 10.0), ("s01", 4.0)):
            rows.append(
                {
                    "station_id": station, "base_time": target - timedelta(hours=1), "target_time": target,
                    "model_version": "test", "bikes_now": 8, "pred_baseline": 8.0, "pred_model": model,
                    "pred_corrected": 8.0, "actual": 10, "created_at": START,
                }
            )
    with engine.begin() as conn:
        conn.execute(db.predictions_log.insert(), rows)


def test_queries_match_the_pipeline_rule(network, sqlite_db):
    log_forecasts(sqlite_db, network)
    # __wrapped__ skips the cache, which outlives a test's database.
    errors = queries.forecast_errors.__wrapped__()
    assert errors["n"].sum() == 24
    assert accuracy.mean_errors(errors)["baseline"] == pytest.approx(2.0)
    assert accuracy.mean_errors(errors)["model"] == pytest.approx(3.0)

    trust = queries.station_trust.__wrapped__()
    assert set(trust.loc[trust["trusted"], "station_id"]) == forecast.trusted_stations(
        forecast._recent_scored(network)
    ) == forecast._trusted_now(network) == {"s00"}


def test_network_timeline_filters_by_area(network, sqlite_db):
    assert queries.network_timeline.__wrapped__(24, "Kitsilano").empty
    assert not queries.network_timeline.__wrapped__(24, "Downtown").empty
