"""Tests for the bike-flow statistics and the database size tile."""

from datetime import datetime, timedelta

import pandas as pd
import pytest
from conftest import START, station_rows
from sqlalchemy.dialects import postgresql

from mobi import db, queries

# 16:00 UTC is 09:00 in Vancouver; 2 November 2026 is a Monday.
MORNING = datetime(2026, 11, 2, 16, 0)
STEP = timedelta(minutes=10)


def _insert(bikes_by_time: dict) -> None:
    rows = [
        {"station_id": "s00", "snapshot_time": time, "num_bikes": bikes, "num_docks": 20 - bikes,
         "is_renting": True, "is_returning": True}
        for time, bikes in bikes_by_time.items()
    ]
    with db.get_engine().begin() as conn:
        conn.execute(db.stations.insert(), station_rows()[:1])
        conn.execute(db.station_status.insert(), rows)


def _flows() -> dict:
    flows = queries.weekday_flows.__wrapped__()
    return {} if flows.empty else flows.set_index("local_hour")["net"].to_dict()


def test_flow_is_the_net_change_per_weekday_hour(sqlite_db):
    _insert({MORNING + i * STEP: bikes for i, bikes in enumerate([10, 7, 7, 8])})

    assert _flows() == {9: -2}


def test_flow_is_averaged_over_the_weekdays_observed(sqlite_db):
    tuesday = MORNING + timedelta(days=1)
    _insert({MORNING: 10, MORNING + STEP: 6, tuesday: 6, tuesday + STEP: 6})

    assert _flows() == {9: -2}  # 4 bikes left on Monday, none on Tuesday


def test_van_moves_gaps_and_weekends_are_left_out(sqlite_db):
    saturday = MORNING + timedelta(days=5)
    _insert({
        MORNING: 10, MORNING + STEP: 2,  # 8 bikes at once: a van
        MORNING + 6 * STEP: 5,  # 50 minutes later: a gap
        MORNING + 7 * STEP: 4,  # riders, in the next hour
        saturday: 4, saturday + STEP: 1,  # a weekend
    })

    assert _flows() == {10: -1}


def test_database_size_and_age_of_the_oldest_rows(sqlite_db):
    _insert({START: 5, START + timedelta(days=2): 5})

    size = queries.database_size.__wrapped__().iloc[0]

    assert size["bytes"] > 0
    assert size["snapshot_days"] == 2
    assert pd.isna(size["forecast_days"])


# The dashboard itself needs the app extra, which a plain test run lacks.


def test_flow_maps_share_one_scale():
    pytest.importorskip("gradio")
    from mobi import app

    flows = pd.DataFrame({
        "station_id": ["a", "a"], "name": ["A", "A"], "area": "Downtown", "lat": 49.28,
        "lon": -123.12, "local_hour": [8, 17], "net": [-2.0, 6.0],
    })

    morning, evening = (app.flow_map(flows, p).data[0].marker for p in ("Morning", "Evening"))

    assert (morning.cmin, morning.cmax) == (evening.cmin, evening.cmax)
    assert (morning.color[0], evening.color[0]) == (-2.0, 6.0)


@pytest.mark.parametrize(
    "megabytes, snapshot_days, word",
    [(300, 10, "OK"), (300, 33, "Check"), (800, 10, "Check"), (950, 10, "Problem")],
)
def test_storage_tile_warns_near_the_limit_or_when_pruning_stops(
    monkeypatch, megabytes, snapshot_days, word
):
    pytest.importorskip("gradio")
    from mobi import app

    engine = type("Engine", (), {"dialect": postgresql.dialect()})
    monkeypatch.setattr(queries, "get_engine", lambda: engine)
    size = pd.Series(
        {"bytes": megabytes * 1e6, "snapshot_days": snapshot_days, "forecast_days": float("nan")}
    )

    assert f" {word}<" in app.storage_card(size)
