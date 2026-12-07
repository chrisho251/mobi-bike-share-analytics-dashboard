"""Read-only queries that feed the dashboard.

Every function only reads. Results are cached for one pipeline cycle, so the
database is read at most once per cycle however many pages are open.
"""

import time
from datetime import timedelta
from functools import lru_cache, wraps
from pathlib import Path

import pandas as pd
from sqlalchemy import case, func, select

from mobi import features, forecast, planning
from mobi.db import (
    get_engine,
    model_runs,
    predictions_log,
    station_status,
    stations,
    weather_hourly,
)

LOCAL_TZ = features.LOCAL_TZ


# The pipeline is started every 10 minutes, at :00, :10 and so on, and has
# written its data within about a minute. Cached results are renewed once per
# cycle, CYCLE_PHASE seconds after each start: the dashboard then reads new
# data while the pipeline's run still keeps Neon awake, instead of waking it
# up again. Refreshing every minute kept Neon awake whenever a page was open,
# which spends the free plan's compute hours.
CYCLE_SECONDS = 600
CYCLE_PHASE = 90


def ttl_cache(seconds: int = CYCLE_SECONDS, phase: int = CYCLE_PHASE):
    """Caches a function's result for a fixed slot of time.

    Args:
        seconds: Length of a slot: a result is reused until the slot ends.
        phase: Offset of the slot boundaries, in seconds past a multiple of
            `seconds` since the epoch.

    Returns:
        A decorator. The wrapped function returns a copy of a DataFrame result,
        so callers can modify it without corrupting the cache. Other results
        are returned as they are and must not be modified.
    """

    def decorator(function):
        @lru_cache(maxsize=16)
        def cached(_bucket, *args):
            return function(*args)

        @wraps(function)
        def wrapper(*args):
            result = cached(int((time.time() - phase) // seconds), *args)
            return result.copy() if isinstance(result, pd.DataFrame) else result

        return wrapper

    return decorator


def to_local(values: pd.Series) -> pd.Series:
    """Converts naive UTC timestamps to Vancouver local time for display.

    Args:
        values: A series of naive UTC datetimes.

    Returns:
        The same instants as timezone-aware Vancouver times.
    """
    return pd.to_datetime(values).dt.tz_localize("UTC").dt.tz_convert(LOCAL_TZ)


@ttl_cache()
def station_list() -> pd.DataFrame:
    """Returns the stations table (see features.load_stations)."""
    return features.load_stations()


def latest_snapshot_time():
    """Returns the newest snapshot time (naive UTC), or None if empty."""
    with get_engine().connect() as conn:
        return conn.execute(select(func.max(station_status.c.snapshot_time))).scalar()


def _since(hours: float):
    """Returns the naive UTC time `hours` before the newest snapshot.

    Windows are anchored on the newest data rather than the clock, so a paused
    collector (or a replayed simulation) still shows its last window.
    """
    latest = latest_snapshot_time()
    return None if latest is None else latest - timedelta(hours=hours)


@ttl_cache()
def overview() -> pd.DataFrame:
    """Returns the latest state and forecast of every station.

    Returns:
        One row per station with metadata, num_bikes, num_docks, fill_ratio,
        snapshot_time and the newest forecasts (pred_baseline, pred_model,
        pred_corrected, target_time). Empty if nothing is stored.
    """
    latest = latest_snapshot_time()
    if latest is None:
        return pd.DataFrame()
    with get_engine().connect() as conn:
        base_time = conn.execute(select(func.max(predictions_log.c.base_time))).scalar()

    status = features.read_query(
        select(station_status.c.station_id, station_status.c.num_bikes, station_status.c.num_docks)
        .where(station_status.c.snapshot_time == latest)
    )
    frame = features.load_stations().merge(status, on="station_id", how="inner")
    forecasts = features.read_query(
        select(
            predictions_log.c.station_id,
            predictions_log.c.target_time,
            predictions_log.c.pred_baseline,
            predictions_log.c.pred_model,
            predictions_log.c.pred_corrected,
        ).where(predictions_log.c.base_time == base_time)
    )
    frame = frame.merge(forecasts, on="station_id", how="left")
    frame["snapshot_time"] = latest
    frame["fill_ratio"] = frame["num_bikes"] / frame["capacity"].where(frame["capacity"] > 0)
    return frame


@ttl_cache()
def network_timeline(hours: int = 24, area: str | None = None) -> pd.DataFrame:
    """Counts empty and full stations at every snapshot.

    Args:
        hours: Length of the window, ending at the newest snapshot.
        area: Count only the stations of this area. None counts all.

    Returns:
        Columns time (Vancouver), empty, full and bikes.
    """
    since = _since(hours)
    if since is None:
        return pd.DataFrame()
    c = station_status.c
    in_area = []
    if area is not None:
        in_area.append(c.station_id.in_(select(stations.c.station_id).where(stations.c.area == area)))
    frame = features.read_query(
        select(
            c.snapshot_time.label("time"),
            func.sum(case((c.num_bikes == 0, 1), else_=0)).label("empty"),
            func.sum(case((c.num_docks == 0, 1), else_=0)).label("full"),
            func.sum(c.num_bikes).label("bikes"),
        )
        .where(c.snapshot_time >= since, *in_area)
        .group_by(c.snapshot_time)
        .order_by(c.snapshot_time)
    )
    frame["time"] = to_local(frame["time"])
    return frame


@ttl_cache()
def forecast_errors(days: int = 14) -> pd.DataFrame:
    """Sums the errors of scored forecasts per target time and area.

    The database does the summing, so the dashboard holds a few thousand rows
    instead of every single forecast.

    Args:
        days: How far back to look, by forecast target time. Forecasts are kept
            for 14 days.

    Returns:
        Columns time (Vancouver), area, n (forecasts), baseline, model,
        corrected (summed absolute errors), actual, pred_baseline and
        pred_corrected (summed bikes). Empty before any scoring.
    """
    since = _since(24 * days)
    if since is None:
        return pd.DataFrame()
    p = predictions_log.c
    frame = features.read_query(
        select(
            p.target_time.label("time"),
            stations.c.area,
            func.count().label("n"),
            func.sum(func.abs(p.actual - p.pred_baseline)).label("baseline"),
            func.sum(func.abs(p.actual - p.pred_model)).label("model"),
            func.sum(func.abs(p.actual - p.pred_corrected)).label("corrected"),
            func.sum(p.actual).label("actual"),
            func.sum(p.pred_baseline).label("pred_baseline"),
            func.sum(p.pred_corrected).label("pred_corrected"),
        )
        .join(stations, stations.c.station_id == p.station_id)
        .where(p.actual.is_not(None), p.target_time >= since)
        .group_by(p.target_time, stations.c.area)
        .order_by(p.target_time)
    )
    if not frame.empty:
        frame["time"] = to_local(frame["time"])
    return frame


@ttl_cache()
def station_trust() -> pd.DataFrame:
    """Returns which forecast the correction uses at each station now.

    Applies the pipeline's own rule (forecast.trusted_stations) to the scored
    forecasts of the last forecast.SELECTION_WINDOW.

    Returns:
        Columns station_id, name, area, n, baseline and model (mean absolute
        error) and trusted (True where the model is used). Empty before any
        scoring.
    """
    since = _since(forecast.SELECTION_WINDOW.total_seconds() / 3600)
    if since is None:
        return pd.DataFrame()
    p = predictions_log.c
    frame = features.read_query(
        select(
            p.station_id,
            stations.c.name,
            stations.c.area,
            func.count().label("n"),
            func.avg(func.abs(p.actual - p.pred_baseline)).label("baseline"),
            func.avg(func.abs(p.actual - p.pred_model)).label("model"),
        )
        .join(stations, stations.c.station_id == p.station_id)
        .where(p.actual.is_not(None), p.target_time > since)
        .group_by(p.station_id, stations.c.name, stations.c.area)
    )
    frame["trusted"] = (frame["n"] >= forecast.SELECTION_MIN_FORECASTS) & (frame["model"] < frame["baseline"])
    return frame


@ttl_cache()
def model_history(limit: int = 2000) -> pd.DataFrame:
    """Returns the most recent training runs, oldest first.

    Args:
        limit: Maximum number of runs.

    Returns:
        model_runs rows with trained_at in Vancouver time.
    """
    runs = features.read_query(
        select(model_runs).order_by(model_runs.c.trained_at.desc()).limit(limit)
    )
    if not runs.empty:
        runs["trained_at"] = to_local(runs["trained_at"])
    return runs.iloc[::-1]


def _per_snapshot(frame: pd.DataFrame) -> pd.DataFrame:
    """Parses snapshot_time (naive UTC) of an aggregate and adds local_hour."""
    frame["snapshot_time"] = pd.to_datetime(frame["snapshot_time"])
    frame["local_hour"] = to_local(frame["snapshot_time"]).dt.hour
    return frame


@ttl_cache()
def fill_by_area_hour(days: int = 7) -> pd.DataFrame:
    """Returns the average fill level by area and local hour of day.

    The database sums fill levels per area and snapshot, so only one row per
    area and snapshot reaches Python, not one per station.

    Args:
        days: How many days of history to average.

    Returns:
        A frame indexed by area with one column per hour (0-23), values in %.
    """
    since = _since(24 * days)
    if since is None:
        return pd.DataFrame()
    c, s = station_status.c, stations.c
    frame = features.read_query(
        select(
            s.area,
            c.snapshot_time,
            func.sum(c.num_bikes * 1.0 / func.nullif(s.capacity, 0)).label("fill"),
            func.count(s.capacity).label("n"),
        )
        .join(stations, stations.c.station_id == c.station_id)
        .where(c.snapshot_time >= since, s.capacity > 0)
        .group_by(s.area, c.snapshot_time)
    )
    if frame.empty:
        return frame
    totals = _per_snapshot(frame).groupby(["area", "local_hour"])[["fill", "n"]].sum()
    return (totals["fill"] / totals["n"] * 100).unstack("local_hour")


@ttl_cache()
def activity_by_hour(days: int = 7) -> pd.DataFrame:
    """Measures how busy the network is by hour, in dry versus rainy hours.

    Activity is the average absolute change in bikes per station between
    consecutive snapshots, a proxy for trips since the feed has no trip data.
    The database sums the changes per snapshot, so Python gets one row per
    snapshot, not one per station.

    Args:
        days: How many days of history to use.

    Returns:
        Columns local_hour, weather ("Dry" or "Rain") and activity.
    """
    since = _since(24 * days)
    if since is None:
        return pd.DataFrame()
    c = station_status.c
    steps = (
        select(
            c.snapshot_time,
            func.abs(c.num_bikes - func.lag(c.num_bikes).over(partition_by=c.station_id, order_by=c.snapshot_time))
            .label("change"),
        )
        .where(c.snapshot_time >= since)
        .subquery()
    )
    frame = features.read_query(
        select(steps.c.snapshot_time, func.sum(steps.c.change).label("total"), func.count(steps.c.change).label("n"))
        .group_by(steps.c.snapshot_time)
    )
    frame = frame[frame["n"] > 0]
    if frame.empty:
        return pd.DataFrame(columns=["local_hour", "weather", "activity"])
    frame = _per_snapshot(frame)
    frame["hour"] = frame["snapshot_time"].dt.floor("h")
    rain = features.load_weather()[["time", "precipitation"]].rename(columns={"time": "hour"})
    frame = features._to_ns(frame, ["hour"]).merge(features._to_ns(rain, ["hour"]), on="hour", how="left")
    frame["weather"] = (frame["precipitation"] > 0).map({True: "Rain", False: "Dry"})
    totals = frame.groupby(["local_hour", "weather"])[["total", "n"]].sum()
    return (totals["total"] / totals["n"]).rename("activity").reset_index()


# A change this large between two snapshots is taken to be a rebalancing van.
VAN_JUMP = 8
# Snapshots further apart than this have a gap between them, so the change
# cannot be placed in an hour.
MAX_STEP = timedelta(minutes=15)


def rider_flows(changes: pd.DataFrame) -> pd.DataFrame:
    """Keeps the changes in bikes that riders, not vans or gaps, explain.

    Args:
        changes: station_id, snapshot_time, previous_time (naive UTC) and
            change (bikes gained since the previous snapshot).

    Returns:
        The remaining rows with local_hour and weekend (Vancouver). A change
        is dated by the start of its step.
    """
    changes = features._to_ns(changes.copy(), ["snapshot_time", "previous_time"])
    step = changes["snapshot_time"] - changes["previous_time"]
    kept = changes[(step <= MAX_STEP) & (changes["change"].abs() < VAN_JUMP)].copy()
    local = to_local(kept["previous_time"])
    kept["local_hour"] = local.dt.hour
    kept["weekend"] = local.dt.day_of_week >= 5
    return kept


def _changes(since) -> pd.DataFrame:
    """Reads every non-zero change in bikes between a station's consecutive snapshots.

    Args:
        since: Naive UTC start of the window.

    Returns:
        Columns station_id, snapshot_time, previous_time and change.
    """
    c = station_status.c
    window = {"partition_by": c.station_id, "order_by": c.snapshot_time}
    steps = (
        select(
            c.station_id,
            c.snapshot_time,
            func.lag(c.snapshot_time).over(**window).label("previous_time"),
            (c.num_bikes - func.lag(c.num_bikes).over(**window)).label("change"),
        )
        .where(c.snapshot_time >= since)
        .subquery()
    )
    return features.read_query(select(steps).where(steps.c.change != 0))


@ttl_cache()
def weekday_flows(days: int = 7) -> pd.DataFrame:
    """Returns each station's average net bike flow by weekday hour.

    Flow is bikes returned minus bikes taken. It is a lower bound on traffic:
    a pickup and a return within the same 10 minutes cancel out. Unchanged
    steps add nothing to a sum, so they are left out in the database.

    Args:
        days: How many days of history to average.

    Returns:
        Columns station_id, name, area, lat, lon, local_hour and net (bikes
        gained per observed weekday in that hour). Hours without any change
        have no row. Empty without weekday data.
    """
    since = _since(24 * days)
    if since is None:
        return pd.DataFrame()
    c = station_status.c
    changes = _changes(since)
    if changes.empty:
        return pd.DataFrame()
    flows = rider_flows(changes)
    flows = flows[~flows["weekend"]]
    if flows.empty:
        return pd.DataFrame()
    # Average over the weekdays observed in each hour: the window's first and
    # last day are partial, so hours can differ by one.
    observed = features.read_query(
        select(c.snapshot_time).where(c.snapshot_time >= since).distinct()
    )
    local = to_local(observed["snapshot_time"])
    local = local[local.dt.day_of_week < 5]
    weekdays = local.dt.date.groupby(local.dt.hour).nunique()
    net = flows.groupby(["station_id", "local_hour"])["change"].sum().rename("net").reset_index()
    net["net"] = net["net"] / net["local_hour"].map(weekdays)
    places = features.load_stations()[["station_id", "name", "area", "lat", "lon"]]
    return net.merge(places, on="station_id")


def _availability(since) -> pd.DataFrame:
    """Reads bikes and free docks of every snapshot since a naive UTC time."""
    c = station_status.c
    return features.read_query(
        select(c.station_id, c.snapshot_time, c.num_bikes, c.num_docks).where(c.snapshot_time >= since)
    )


def _state_counts(since) -> pd.DataFrame:
    """Counts each station's empty, full and available snapshots in the database.

    Returns:
        Columns station_id and planning.STATE_COLUMNS, as
        planning.losses_from_counts expects.
    """
    c = station_status.c
    counted = {
        "empty": (c.num_bikes == 0) & (c.num_docks > 0),
        "full": (c.num_docks == 0) & (c.num_bikes > 0),
        "available": c.num_bikes > 0,
    }
    return features.read_query(
        select(c.station_id, *(func.sum(case((test, 1), else_=0)).label(name) for name, test in counted.items()))
        .where(c.snapshot_time >= since)
        .group_by(c.station_id)
    )


def _step_since(since) -> float:
    """Returns the usual hours between snapshots since a naive UTC time."""
    c = station_status.c
    times = features.read_query(select(c.snapshot_time).where(c.snapshot_time >= since).distinct())
    return planning.step_hours(times["snapshot_time"])


@ttl_cache()
def station_losses(days: int = 7) -> pd.DataFrame:
    """Estimates the rentals and fares each station lost while empty.

    Snapshots are counted in the database, so memory does not grow with the
    number of snapshots in the window.

    Args:
        days: How many days of history to use.

    Returns:
        The columns of planning.station_losses plus name and area, largest
        lost_fares first. Empty without data.
    """
    since = _since(24 * days)
    if since is None:
        return pd.DataFrame()
    changes = _changes(since)
    riders = rider_flows(changes)[["station_id", "change"]] if not changes.empty else pd.DataFrame(
        columns=["station_id", "change"]
    )
    del changes
    table = planning.losses_from_counts(_state_counts(since), riders, _step_since(since))
    names = features.load_stations()[["station_id", "name", "area"]]
    return table.merge(names, on="station_id")


@ttl_cache()
def losses_today() -> pd.DataFrame:
    """Estimates the fares lost since local midnight of the newest snapshot.

    Each station's empty hours today are priced with its pickup rate over the
    last 7 days.

    Returns:
        Columns station_id, name, area, empty_hours and lost_fares. Empty
        without data.
    """
    latest = latest_snapshot_time()
    rates = station_losses(7)
    if latest is None or rates.empty:
        return pd.DataFrame()
    midnight = to_local(pd.Series([latest])).iloc[0].normalize()
    status = _availability(midnight.tz_convert("UTC").tz_localize(None).to_pydatetime())
    step = planning.step_hours(status["snapshot_time"])
    empty = ((status["num_bikes"] == 0) & (status["num_docks"] > 0)).groupby(status["station_id"]).sum() * step
    empty = empty.rename("empty_hours")
    table = rates[["station_id", "name", "area", "pickups_per_hour"]].merge(empty.reset_index(), on="station_id")
    table["lost_fares"] = table["empty_hours"] * table["pickups_per_hour"] * planning.FARE_CAD
    return table.drop(columns="pickups_per_hour")


@ttl_cache()
def rain_effects(days: int = 14) -> pd.DataFrame:
    """Measures the change in riding in rainy hours for each part of the day.

    Args:
        days: How many days of history to use.

    Returns:
        Output of planning.rain_effects.
    """
    return planning.rain_effects(activity_by_hour(days))


@ttl_cache()
def weather_for_day(offset_days: int = 1) -> tuple[pd.Timestamp | None, pd.DataFrame]:
    """Returns the hourly weather of a day relative to the newest snapshot.

    Args:
        offset_days: 1 for the day after the newest snapshot's local day.

    Returns:
        A tuple (local date, output of planning.day_weather). The date is None
        without data.
    """
    latest = latest_snapshot_time()
    if latest is None:
        return None, pd.DataFrame()
    day = to_local(pd.Series([latest])).iloc[0].normalize() + pd.Timedelta(days=offset_days)
    return day, planning.day_weather(features.load_weather(), day, LOCAL_TZ)


@ttl_cache()
def rainy_hours(days: int = 14) -> int:
    """Counts the past hours with rain in the last `days` days of weather."""
    since = _since(24 * days)
    weather = features.load_weather()
    if since is None or weather.empty:
        return 0
    latest = latest_snapshot_time()
    past = weather[(weather["time"] >= since) & (weather["time"] <= latest)]
    return int((past["precipitation"] > 0).sum())


@ttl_cache()
def database_size() -> pd.DataFrame:
    """Measures the database and how far back its history reaches.

    Returns:
        One row with bytes, snapshot_days and forecast_days (age of the oldest
        row in days, measured from the newest snapshot; NaN without rows).
    """
    engine = get_engine()
    latest = latest_snapshot_time()
    with engine.connect() as conn:
        if engine.dialect.name == "postgresql":
            size = conn.execute(select(func.pg_database_size(func.current_database()))).scalar()
        else:
            size = Path(engine.url.database).stat().st_size
        oldest = [
            conn.execute(select(func.min(column))).scalar()
            for column in (station_status.c.snapshot_time, predictions_log.c.target_time)
        ]
    ages = [
        float("nan") if latest is None or value is None else (latest - value) / timedelta(days=1)
        for value in oldest
    ]
    return pd.DataFrame([{"bytes": size, "snapshot_days": ages[0], "forecast_days": ages[1]}])


@ttl_cache()
def daily_completeness(days: int = 7) -> pd.DataFrame:
    """Measures how much of each day's expected data was collected.

    A full day has 144 snapshots (one every 10 minutes). For the current day
    only the slots up to the newest snapshot are expected.

    Args:
        days: Number of days to show, ending with the current one (fewer if
            collection started more recently).

    Returns:
        Columns day (Vancouver date), snapshots, expected and percent.
    """
    latest = latest_snapshot_time()
    if latest is None:
        return pd.DataFrame()
    times = features.read_query(
        select(station_status.c.snapshot_time)
        .where(station_status.c.snapshot_time >= latest - timedelta(days=days))
        .distinct()
    )
    local = to_local(times["snapshot_time"])
    counts = local.dt.date.value_counts().sort_index()
    latest_local = _local_timestamp(latest)
    # Days before collection started would read as failures, so start there.
    first_day = max(latest_local.date() - timedelta(days=days - 1), counts.index.min())
    frame = pd.DataFrame({"day": pd.date_range(first_day, latest_local.date(), freq="D").date})
    frame["snapshots"] = frame["day"].map(counts).fillna(0).astype(int)
    midnight = latest_local.normalize()
    elapsed_slots = int((latest_local - midnight) / timedelta(minutes=10)) + 1
    frame["expected"] = [elapsed_slots if d == latest_local.date() else 144 for d in frame["day"]]
    frame["percent"] = (frame["snapshots"] / frame["expected"] * 100).clip(upper=100)
    return frame


def _local_timestamp(value) -> pd.Timestamp:
    """Converts one naive UTC timestamp to Vancouver time."""
    return pd.Timestamp(value).tz_localize("UTC").tz_convert(LOCAL_TZ)


@ttl_cache()
def stations_per_snapshot(hours: int = 48) -> pd.DataFrame:
    """Counts the stations present in each snapshot.

    Args:
        hours: Length of the window, ending at the newest snapshot.

    Returns:
        Columns time (Vancouver) and stations.
    """
    since = _since(hours)
    if since is None:
        return pd.DataFrame()
    c = station_status.c
    frame = features.read_query(
        select(c.snapshot_time.label("time"), func.count().label("stations"))
        .where(c.snapshot_time >= since)
        .group_by(c.snapshot_time)
        .order_by(c.snapshot_time)
    )
    frame["time"] = to_local(frame["time"])
    return frame


@ttl_cache()
def pipeline_status() -> pd.DataFrame:
    """Summarises the freshness and completeness of every pipeline output.

    Returns:
        One row with last_snapshot, snapshots_24h, stations_reporting,
        stations_total, last_weather_fetch, last_model_run, last_model_mae,
        last_baseline_mae and overdue_forecasts (forecasts whose target passed
        more than 15 minutes ago without an actual, although a snapshot near
        the target exists to score them; a missed snapshot is not a scoring
        fault, and the Collection tile already reports it).
    """
    latest = latest_snapshot_time()
    s, p = station_status.c, predictions_log.c
    with get_engine().connect() as conn:
        last_weather = conn.execute(select(func.max(weather_hourly.c.fetched_at))).scalar()
        last_run = conn.execute(select(model_runs).order_by(model_runs.c.trained_at.desc()).limit(1)).first()
        stations_total = conn.execute(select(func.count()).select_from(stations)).scalar()
        snapshots_24h = reporting = overdue = 0
        if latest is not None:
            snapshots_24h = conn.execute(
                select(func.count(s.snapshot_time.distinct())).where(s.snapshot_time > latest - timedelta(hours=24))
            ).scalar()
            reporting = conn.execute(
                select(func.count()).select_from(station_status).where(s.snapshot_time == latest)
            ).scalar()
            observed = (
                select(s.station_id)
                .where(
                    s.station_id == p.station_id,
                    s.snapshot_time.between(
                        p.target_time - features.MATCH_TOLERANCE, p.target_time + features.MATCH_TOLERANCE
                    ),
                )
                .exists()
            )
            overdue = conn.execute(
                select(func.count()).select_from(predictions_log).where(
                    p.actual.is_(None),
                    p.target_time < latest - timedelta(minutes=15),
                    p.target_time > latest - timedelta(hours=12),
                    observed,
                )
            ).scalar()
    return pd.DataFrame(
        [
            {
                "last_snapshot": latest,
                "snapshots_24h": snapshots_24h,
                "stations_reporting": reporting,
                "stations_total": stations_total,
                "last_weather_fetch": last_weather,
                "last_model_run": last_run.trained_at if last_run else None,
                "last_model_mae": last_run.mae_model if last_run else None,
                "last_baseline_mae": last_run.mae_baseline if last_run else None,
                "overdue_forecasts": overdue,
            }
        ]
    )


@ttl_cache()
def station_history(station_id: str, hours: int = 24) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns one station's recent bike counts and its forecasts.

    Args:
        station_id: The station to inspect.
        hours: Length of the window, ending at the newest snapshot.

    Returns:
        A tuple (history, forecasts): history has time and num_bikes;
        forecasts has time, pred_baseline, pred_model, pred_corrected and actual. Times are
        Vancouver local time.
    """
    since = _since(hours)
    if since is None:
        return pd.DataFrame(), pd.DataFrame()
    s, p = station_status.c, predictions_log.c
    history = features.read_query(
        select(s.snapshot_time.label("time"), s.num_bikes)
        .where(s.station_id == station_id, s.snapshot_time >= since)
        .order_by(s.snapshot_time)
    )
    forecasts = features.read_query(
        select(p.target_time.label("time"), p.pred_baseline, p.pred_model, p.pred_corrected, p.actual)
        .where(p.station_id == station_id, p.target_time >= since)
        .order_by(p.target_time)
    )
    for frame in (history, forecasts):
        if not frame.empty:
            frame["time"] = to_local(frame["time"])
    return history, forecasts
