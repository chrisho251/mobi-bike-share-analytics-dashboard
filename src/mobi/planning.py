"""Turns availability data and the weather forecast into money and plans.

Two questions a dispatcher or planner asks every day:

1. Where is money being lost? ``station_losses`` estimates the rentals each
   station missed while it was empty, from how often riders take a bike there
   when it has one, and prices them at the minimum fare.
2. How should tomorrow be staffed? ``rain_effects`` measures how much riding
   changes in rainy hours for each part of the day, and ``tomorrow_plan`` applies
   it to tomorrow's hourly forecast and words a plan.

All functions are pure: they take DataFrames and return DataFrames or text.
"""

import pandas as pd

# Mobi's pay-per-ride price, the smallest amount a missed rental loses.
FARE_CAD = 3.0
# Snapshots are taken every 10 minutes unless the data says otherwise.
DEFAULT_STEP_HOURS = 10 / 60

# Parts of the day, as [start, end) local hours.
WINDOWS = {
    "Morning commute": (7, 10),
    "Midday": (10, 16),
    "Evening commute": (16, 19),
    "Evening": (19, 23),
}
COMMUTE_WINDOWS = ("Morning commute", "Evening commute")
# Areas where riders end leisure trips by the water: busy on dry days, quiet in rain.
LEISURE_AREAS = ("West End", "Stanley Park & Coal Harbour")
# A window's rain effect is measured only from at least this many hours with rain.
MIN_RAIN_HOURS = 2
# Gusts above this speed (km/h) make riding unsafe on exposed routes.
STRONG_WIND_KMH = 40


def step_hours(times: pd.Series) -> float:
    """Returns the usual time between snapshots, in hours.

    Args:
        times: Snapshot times, with repeats.

    Returns:
        The median gap between distinct times, or DEFAULT_STEP_HOURS when
        there are fewer than two.
    """
    distinct = pd.Series(pd.to_datetime(times).unique()).sort_values()
    if len(distinct) < 2:
        return DEFAULT_STEP_HOURS
    return distinct.diff().median().total_seconds() / 3600


def station_losses(status: pd.DataFrame, rider_changes: pd.DataFrame, step: float) -> pd.DataFrame:
    """Estimates the rentals and fares each station lost while it was empty.

    A station's pickup rate is the bikes riders took per hour while it had a
    bike to take. Its lost rentals are that rate times the hours it was empty.
    Snapshots miss a pickup and return made between them, so the result is a
    lower bound. A snapshot with neither bikes nor docks means the station was
    out of service, not empty or full, so it counts as neither.

    Args:
        status: Snapshots with station_id, num_bikes and num_docks.
        rider_changes: Changes in bikes explained by riders, with station_id
            and change (negative for pickups), as returned by
            queries.rider_flows.
        step: Hours between snapshots.

    Returns:
        One row per station with empty_hours, full_hours, pickups_per_hour,
        lost_rentals and lost_fares, largest lost_fares first.
    """
    if status.empty:
        return losses_from_counts(pd.DataFrame(columns=["station_id", *STATE_COLUMNS]), rider_changes, step)
    states = status.assign(
        empty=(status["num_bikes"] == 0) & (status["num_docks"] > 0),
        full=(status["num_docks"] == 0) & (status["num_bikes"] > 0),
        available=status["num_bikes"] > 0,
    )
    counts = states.groupby("station_id")[list(STATE_COLUMNS)].sum().reset_index()
    return losses_from_counts(counts, rider_changes, step)


# Snapshot counts per station that losses_from_counts expects.
STATE_COLUMNS = ("empty", "full", "available")


def losses_from_counts(counts: pd.DataFrame, rider_changes: pd.DataFrame, step: float) -> pd.DataFrame:
    """Estimates lost rentals and fares from per-station snapshot counts.

    The same estimate as station_losses, for callers that count snapshots in
    the database instead of reading every one.

    Args:
        counts: One row per station with station_id and the number of
            snapshots that were empty, full and available (with a bike).
        rider_changes: As in station_losses.
        step: Hours between snapshots.

    Returns:
        As station_losses.
    """
    if counts.empty:
        return pd.DataFrame(
            columns=["station_id", "empty_hours", "full_hours", "pickups_per_hour", "lost_rentals", "lost_fares"]
        )
    table = counts.set_index("station_id")[list(STATE_COLUMNS)].astype(float) * step
    pickups = (-rider_changes["change"].clip(upper=0)).groupby(rider_changes["station_id"]).sum()
    table["pickups_per_hour"] = (pickups.reindex(table.index).fillna(0) / table["available"]).where(
        table["available"] > 0, 0.0
    )
    table = table.rename(columns={"empty": "empty_hours", "full": "full_hours"})
    table["lost_rentals"] = table["empty_hours"] * table["pickups_per_hour"]
    table["lost_fares"] = table["lost_rentals"] * FARE_CAD
    return (
        table.drop(columns="available")
        .reset_index()
        .sort_values("lost_fares", ascending=False, ignore_index=True)
    )


def rain_effects(activity: pd.DataFrame) -> pd.DataFrame:
    """Measures how much riding changes in rain, for each part of the day.

    Args:
        activity: Columns local_hour, weather ("Dry" or "Rain") and activity,
            as returned by queries.activity_by_hour.

    Returns:
        One row per WINDOWS entry with dry, rain (mean activity), rain_hours
        (hours of the day with rainy data) and change (percent; NaN when fewer
        than MIN_RAIN_HOURS hours had rain).
    """
    rows = []
    pivot = (
        activity.pivot_table(index="local_hour", columns="weather", values="activity")
        if not activity.empty
        else pd.DataFrame()
    )
    for window, (start, end) in WINDOWS.items():
        part = pivot[(pivot.index >= start) & (pivot.index < end)] if not pivot.empty else pivot
        dry = part["Dry"].mean() if "Dry" in part else float("nan")
        rain = part["Rain"].dropna() if "Rain" in part else pd.Series(dtype=float)
        change = (rain.mean() / dry - 1) * 100 if len(rain) >= MIN_RAIN_HOURS and dry > 0 else float("nan")
        rows.append({"window": window, "dry": dry, "rain": rain.mean(), "rain_hours": len(rain), "change": change})
    return pd.DataFrame(rows)


def window_of(hour: int) -> str | None:
    """Returns the WINDOWS entry a local hour belongs to, or None at night."""
    for window, (start, end) in WINDOWS.items():
        if start <= hour < end:
            return window
    return None


def day_weather(weather: pd.DataFrame, day: pd.Timestamp, tz: str) -> pd.DataFrame:
    """Selects one local day of hourly weather.

    Args:
        weather: Columns time (naive UTC), precipitation and wind_speed.
        day: The local date wanted.
        tz: The local time zone.

    Returns:
        Columns hour (local), precipitation, wind_speed and rain (bool), one row
        per hour available, ordered by hour.
    """
    if weather.empty:
        return pd.DataFrame(columns=["hour", "precipitation", "wind_speed", "rain"])
    weather = weather.reset_index(drop=True)
    local = pd.to_datetime(weather["time"]).dt.tz_localize("UTC").dt.tz_convert(tz)
    chosen = weather[local.dt.date == pd.Timestamp(day).date()].assign(hour=local.dt.hour)
    chosen = chosen.drop_duplicates("hour").sort_values("hour")
    return chosen.assign(rain=chosen["precipitation"] > 0)[["hour", "precipitation", "wind_speed", "rain"]].reset_index(
        drop=True
    )


def _spans(hours: list[int]) -> str:
    """Words consecutive hours as ranges, e.g. [11, 12, 13, 18] -> "11:00 to 14:00 and 18:00 to 19:00"."""
    spans, start = [], None
    for i, hour in enumerate(hours):
        if start is None:
            start = hour
        if i == len(hours) - 1 or hours[i + 1] != hour + 1:
            spans.append(f"{start}:00 to {hour + 1}:00")
            start = None
    return " and ".join(spans)


def expected_riding(hours: pd.DataFrame, effects: pd.DataFrame) -> pd.Series:
    """Expected riding per hour, as a percentage of a dry hour at the same time.

    Args:
        hours: Output of day_weather.
        effects: Output of rain_effects.

    Returns:
        A series indexed by hour: 100 in dry hours and at night, 100 plus the
        measured change in rainy hours. A measured rise is shown as 100: the
        plan never adds staff for rain on a few rainy hours.
    """
    change = effects.set_index("window")["change"]
    values = []
    for hour, rain in zip(hours["hour"], hours["rain"]):
        window = window_of(hour)
        effect = change.get(window) if window else None
        values.append(100 + min(effect, 0) if rain and effect is not None and pd.notna(effect) else 100.0)
    return pd.Series(values, index=hours["hour"], dtype=float)


def tomorrow_plan(hours: pd.DataFrame, effects: pd.DataFrame, day: pd.Timestamp) -> tuple[str, list[str]]:
    """Words a staffing plan for one day from its hourly forecast.

    Args:
        hours: Output of day_weather for that day.
        effects: Output of rain_effects.
        day: The local date the plan is for.

    Returns:
        A tuple (headline, list of plan lines).
    """
    day = pd.Timestamp(day)
    label = f"{day:%A} {day.day} {day:%b}"
    if hours.empty:
        return f"{label}: no forecast yet", ["The weather forecast is fetched every hour; check back later."]
    change = effects.set_index("window")["change"]
    # Rain at night, outside every window, changes no shift.
    rainy = hours[hours["rain"] & hours["hour"].map(lambda h: window_of(h) is not None)]
    wet = {}
    for window, (start, end) in WINDOWS.items():
        in_window = rainy[(rainy["hour"] >= start) & (rainy["hour"] < end)]
        if len(in_window) >= max(1, (end - start) // 2):
            wet[window] = change.get(window)
    weekend = day.day_of_week >= 5
    lines = []

    if not wet:
        headline = f"{label}: dry" if rainy.empty else f"{label}: light showers only"
        lines.append("Plan the usual shifts.")
        if weekend:
            lines.append(
                f"Dry weekend: leisure stations in {' and '.join(LEISURE_AREAS)} fill up in the afternoon. "
                "Plan a run to empty them."
            )
    else:
        headline = f"{label}: rain {_spans(rainy['hour'].tolist())}"
        for window in COMMUTE_WINDOWS:
            if window in wet:
                effect = wet[window]
                measured = f" ({effect:+.0f} % in past rainy hours)" if pd.notna(effect) else ""
                lines.append(f"Keep the {window.lower()} shift: commuters keep riding in the rain{measured}.")
        if "Midday" in wet:
            effect = wet["Midday"]
            size = f"about {abs(effect):.0f} % less" if pd.notna(effect) and effect < 0 else "less"
            lines.append(
                f"Expect {size} riding at midday. Move one midday van to battery swaps, repairs and dock checks."
            )
            lines.append(f"Lower the priority of {' and '.join(LEISURE_AREAS)} stations until the rain stops.")
        if "Evening" in wet:
            effect = wet["Evening"]
            size = f" with about {abs(effect):.0f} % less riding" if pd.notna(effect) and effect < 0 else ""
            lines.append(f"Expect a quiet evening{size}: the last run can end earlier.")
        if not {"Midday", *COMMUTE_WINDOWS} & wet.keys():
            lines.insert(0, "Plan the usual day shifts.")
    windy = hours["wind_speed"].max()
    if pd.notna(windy) and windy >= STRONG_WIND_KMH:
        lines.append(f"Strong wind up to {windy:.0f} km/h: consider a safety notice to riders.")
    return headline, lines
