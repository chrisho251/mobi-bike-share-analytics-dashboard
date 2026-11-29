"""Gradio dashboard for Mobi dispatchers and the team running the pipeline.

Twenty panels in six tabs:

* Live Overview     - station map; empty/full stations over the last 24 h.
* Next-Hour Actions - the problem and first action; van trips; stations at risk.
* Forecast Accuracy - error versus the baseline; predicted versus actual bikes;
                      error per hour, area and day; model training runs; which
                      forecast each station uses.
* Station Explorer  - one station's bikes and forecasts.
* Demand Patterns   - fill level by area and hour; activity in dry vs rain;
                      where bikes leave and arrive on weekdays.
* Monitoring        - status board with database size; daily data completeness; stations reporting.

Run with: uv run --extra app python -m mobi.app
"""

import os

import gradio as gr
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from mobi import accuracy, actions, config, features, queries, summary
from mobi.accuracy import ALL_AREAS, CUSTOM_PERIOD, PERIODS
from mobi.ingest import utcnow
from mobi.pipeline import PREDICTION_RETENTION, STATUS_RETENTION

REFRESH_SECONDS = 60
MAX_TRIPS = 25
DEFAULT_TRIPS = 10
DEFAULT_PERIOD = "Last 7 days"
ALL_STATIONS = "All stations"
EMPTY_NOW = "Empty now"
FULL_NOW = "Full now"
AT_RISK = "At risk in the next hour"
MAP_FILTERS = [ALL_STATIONS, EMPTY_NOW, FULL_NOW, AT_RISK]
ALL_RISKS = "All risks"
HISTORY_WINDOWS = {"Last 24 hours": 24, "Last 3 days": 72, "Last 7 days": 168}
TRIP_HEADERS = {
    "trip": "Trip", "pickup": "Pick up at", "bikes": "Bikes", "drop_offs": "Drop off at (bikes)",
    "farthest_km": "Farthest (km)", "reason": "Fixes",
}
RISK_HEADERS = {
    "station": "Station", "area": "Area", "bikes_now": "Bikes now", "forecast_bikes": "In 1 hour",
    "capacity": "Docks", "forecast_full_pct": "Full (%)", "risk": "Risk", "action": "Suggested action",
}
TRUST_HEADERS = {
    "name": "Station", "area": "Area", "forecast_used": "Forecast used", "baseline_error": "Baseline error",
    "model_error": "Model error", "difference": "Difference",
}
FORECAST_LABELS = {"baseline": "Baseline (no change)", "model": "Model", "corrected": "Corrected"}
IS_SIMULATION = config.is_simulation()

RESIZE_PLOTS = "() => { setTimeout(() => window.dispatchEvent(new Event('resize')), 200); }"
# Changes to the method itself, shown on the live trend so that they are not
# mistaken for the model learning.
METHOD_CHANGES = {"2026-11-23 21:45": "model redesigned"}

AUDIENCE = """**Who it is for:** the dispatchers who send Mobi's vans around Vancouver.

**The problem:** riders cannot rent from an empty station or return a bike to a full one,
and a van can only fix a few stations an hour.

Refreshes every minute; new data arrives every 10 minutes."""
DECISIONS = """**What it helps them decide, every hour:**

1. Which stations will run empty or full next? *Live Overview, Next-Hour Actions*
2. Which van trips come first, with how many bikes? *Next-Hour Actions*
3. Can the forecast be trusted, or is "no change" safer? *Forecast Accuracy, Station Explorer*
4. Planners: which areas and hours need a van as routine? *Demand Patterns*"""
CORRECTION_NOTE = """**How the forecast corrects itself.** Every 10 minutes, three forecasts of the bikes
one hour ahead are stored for every station:

1. The **baseline** says nothing will change. It is hard to beat, because most stations do not change in an hour.
2. The **model** (gradient-boosted trees) is retrained every hour on the newest data.
3. The **corrected** forecast uses the model only at stations where it beat the baseline over the last 24 hours.

One hour later the real count is stored next to each forecast. Those errors decide which
forecast every station uses next, so a station where the model keeps failing goes back to
the baseline without anyone stepping in."""

# Forecast colours are fixed per series: the baseline is a neutral reference.
SERIES_COLORS = {"baseline": "#8a8984", "model": "#2a78d6", "corrected": "#eb6834"}
WEATHER_COLORS = {"Dry": "#eda100", "Rain": "#2a78d6"}
PERCENT_COLORBAR = {
    "title": {"text": "Full (%)", "side": "right"},
    "tickvals": [0, 25, 50, 75, 100],
}
EMPTY_MESSAGE = "No data yet: the collector has not stored any snapshot."
NO_FORECAST_MESSAGE = (
    "No scored forecasts yet. Forecasts are compared with reality one hour "
    "after they are made."
)


def _style(figure: go.Figure, height: int = 380) -> go.Figure:
    """Applies the shared layout: white background, light grid, legend top right.

    Args:
        figure: The figure to style.
        height: Height in pixels.

    Returns:
        The same figure.
    """
    figure.update_layout(
        height=height,
        template="plotly_white",
        margin={"l": 50, "r": 20, "t": 30, "b": 40},
        legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 1, "xanchor": "right", "title_text": ""},
        hovermode="x unified",
    )
    return figure


def _local(timestamp) -> pd.Timestamp:
    """Converts a naive UTC timestamp to Vancouver time."""
    return pd.Timestamp(timestamp).tz_localize("UTC").tz_convert(queries.LOCAL_TZ)


def _minutes_ago(timestamp) -> int:
    """Returns how many minutes before now a naive UTC timestamp is."""
    return int((utcnow() - pd.Timestamp(timestamp)).total_seconds() // 60)


# ---------------------------------------------------------------- Live Overview


def live_kpis(frame: pd.DataFrame) -> str:
    """Summarises the network state in one Markdown line.

    Args:
        frame: Output of queries.overview().

    Returns:
        Data age, bikes available and empty/full station counts.
    """
    if frame.empty:
        return EMPTY_MESSAGE
    latest = frame["snapshot_time"].iloc[0]
    return (
        f"**Data from {_local(latest):%a %H:%M}** ({_minutes_ago(latest)} min ago) | "
        f"{len(frame)} stations | **{int(frame['num_bikes'].sum())}** bikes available | "
        f"**{int((frame['num_bikes'] == 0).sum())}** empty | "
        f"**{int((frame['num_docks'] == 0).sum())}** full"
    )


def filter_area(frame: pd.DataFrame, area: str) -> pd.DataFrame:
    """Keeps the stations of one area, or all for ALL_AREAS."""
    if frame.empty or area == ALL_AREAS:
        return frame
    return frame[frame["area"] == area]


def filter_stations(frame: pd.DataFrame, show: str) -> pd.DataFrame:
    """Keeps the stations in one state.

    Args:
        frame: Output of queries.overview().
        show: One of MAP_FILTERS.

    Returns:
        The matching rows.
    """
    if show == EMPTY_NOW:
        return frame[frame["num_bikes"] == 0]
    if show == FULL_NOW:
        return frame[frame["num_docks"] == 0]
    if show == AT_RISK:
        risks = actions.at_risk_stations(frame)
        return frame[frame["name"].isin(risks["station"])] if not risks.empty else frame.iloc[0:0]
    return frame


def map_view(frame: pd.DataFrame, area: str) -> dict:
    """Returns the map centre and zoom for an area."""
    if area == ALL_AREAS:
        return {"center": {"lat": config.VANCOUVER_LAT, "lon": config.VANCOUVER_LON}, "zoom": 11.6}
    return {"center": {"lat": frame["lat"].mean(), "lon": frame["lon"].mean()}, "zoom": 12}


def station_map(frame: pd.DataFrame, show: str = ALL_STATIONS, area: str = ALL_AREAS) -> go.Figure | None:
    """Draws the stations on a map, coloured by how full they are.

    Args:
        frame: Output of queries.overview().
        show: One of MAP_FILTERS.
        area: The area the frame was filtered to, which sets the view.

    Returns:
        A Plotly map, or None without data.
    """
    if frame.empty:
        return None
    view = map_view(frame, area)
    frame = filter_stations(frame, show)
    if frame.empty:
        # An empty frame has no colour values to plot: keep the bare map.
        figure = go.Figure(go.Scattermap())
        figure.update_layout(
            height=520, margin={"l": 0, "r": 0, "t": 36, "b": 0},
            title={"text": f"No station matches \"{show}\" right now", "font": {"size": 14}},
            map={"style": "open-street-map", **view},
        )
        return figure
    frame = frame.assign(fill_percent=(frame["fill_ratio"] * 100).round())
    figure = px.scatter_map(
        frame,
        lat="lat",
        lon="lon",
        color="fill_percent",
        range_color=(0, 100),
        color_continuous_scale="Viridis",
        hover_name="name",
        hover_data={"num_bikes": True, "num_docks": True, "pred_corrected": ":.1f", "lat": False, "lon": False},
        labels={
            "fill_percent": "Full (%)", "num_bikes": "Bikes", "num_docks": "Free docks",
            "pred_corrected": "Bikes in 1 hour",
        },
        **view,
        height=520,
        map_style="open-street-map",
    )
    figure.update_traces(marker={"size": 11})
    figure.update_layout(margin={"l": 0, "r": 0, "t": 36, "b": 0}, coloraxis_colorbar=PERCENT_COLORBAR)
    return figure


def empty_full_chart(area: str = ALL_AREAS) -> go.Figure | None:
    """Plots how many stations were empty or full over the last 24 hours.

    Args:
        area: An area name, or ALL_AREAS.

    Returns:
        A line chart, or None without data.
    """
    timeline = queries.network_timeline(24, None if area == ALL_AREAS else area)
    if timeline.empty:
        return None
    long = timeline.melt(id_vars="time", value_vars=["empty", "full"], var_name="state", value_name="stations")
    long["state"] = long["state"].map({"empty": "Empty (no bikes)", "full": "Full (no docks)"})
    figure = px.line(
        long,
        x="time",
        y="stations",
        color="state",
        color_discrete_sequence=["#e34948", "#6250d6"],
        labels={"time": "", "stations": "Stations"},
    )
    return _style(figure, 300)


# ------------------------------------------------------------ Next-Hour Actions


def problem_summary(risks: pd.DataFrame, trips: pd.DataFrame, moves: pd.DataFrame, target: pd.Timestamp) -> str:
    """Words the problem and the first action.

    Args:
        risks: Output of actions.suggest_actions(), filtered.
        trips: Output of actions.plan_trips(), limited to the trips available.
        moves: The filtered moves behind all trips.
        target: The Vancouver time the forecast is for.

    Returns:
        Markdown with the problem, the first action and what the trips cover.
    """
    if risks.empty:
        return f"**Forecast for {target:%H:%M}:** no station in this selection is at risk. No action needed."
    counts = risks["risk"].value_counts()
    stuck = int(risks["action"].str.startswith("No ").sum())
    lines = [
        f"**Problem (forecast for {target:%H:%M}).** **{counts.get(actions.EMPTY_SOON, 0)}** stations will be "
        f"nearly empty and **{counts.get(actions.FULL_SOON, 0)}** nearly full."
    ]
    if trips.empty:
        lines.append("**Action.** No van trip within 2 km can fix these stations.")
    else:
        first = trips.iloc[0]
        lines.append(
            f"**First action.** Collect **{first['bikes']}** bikes at **{first['pickup']}** and deliver to "
            f"{first['drop_offs']}."
        )
        lines.append(
            f"**What the {len(trips)} most urgent trips achieve.** Together they move **{int(trips['bikes'].sum())}** of the "
            f"**{int(moves['bikes'].sum())}** bikes that should move."
        )
    if stuck:
        lines.append(
            f"**Left over.** {stuck} stations have no suitable station within {actions.MAX_KM:g} km "
            "(see the action column): send a van from farther away, or point riders to a neighbouring station."
        )
    return "\n\n".join(lines)


def action_tables(
    frame: pd.DataFrame,
    area: str = ALL_AREAS,
    risk: str = ALL_RISKS,
    van_capacity: int = actions.VAN_CAPACITY,
    trips_available: int = DEFAULT_TRIPS,
) -> tuple[str, pd.DataFrame, pd.DataFrame]:
    """Builds the summary and both tables of the actions tab.

    Args:
        frame: Output of queries.overview().
        area: An area name, or ALL_AREAS.
        risk: A risk label of actions, or ALL_RISKS.
        van_capacity: Bikes one van carries per trip.
        trips_available: How many trips the vans can make this hour.

    Returns:
        A tuple (summary Markdown, suggested van trips, stations at risk).
    """
    if frame.empty or frame["pred_corrected"].isna().all():
        return "No forecast yet.", pd.DataFrame(), pd.DataFrame()
    moves = actions.plan_moves(frame)
    risks = actions.suggest_actions(actions.at_risk_stations(frame), moves)
    if not risks.empty:
        if area != ALL_AREAS:
            risks = risks[risks["area"] == area]
        if risk != ALL_RISKS:
            risks = risks[risks["risk"] == risk]
    moves = actions.filter_moves(
        moves, frame, None if area == ALL_AREAS else area, None if risk == ALL_RISKS else risk
    )
    trips = actions.plan_trips(moves, int(van_capacity)).head(int(trips_available))
    target = _local(frame["target_time"].dropna().iloc[0])
    summary = problem_summary(risks, trips, moves, target)
    return summary, trips.rename(columns=TRIP_HEADERS), risks.rename(columns=RISK_HEADERS)


# ------------------------------------------------------------ Forecast Accuracy


def _versus(error: float, baseline: float) -> str:
    """Words how an error compares with the baseline's."""
    if baseline == 0:
        return "no baseline error to compare with"
    change = (error / baseline - 1) * 100
    if abs(change) < 0.5:
        return "level with the baseline"
    return f"{abs(change):.1f}% {'worse' if change > 0 else 'better'} than the baseline"


def accuracy_headline(errors: pd.DataFrame) -> str:
    """Summarises the error of each forecast over the selection.

    Args:
        errors: Selected rows of queries.forecast_errors().

    Returns:
        Markdown with the errors of the whole period and, for periods of two
        days or more, of its first and last 24 hours.
    """
    if errors.empty:
        return NO_FORECAST_MESSAGE
    whole = accuracy.mean_errors(errors)
    lines = [
        f"**Whole period** (mean error in bikes, lower is better): baseline **{whole['baseline']:.3f}**, "
        f"model **{whole['model']:.3f}** ({_versus(whole['model'], whole['baseline'])}), corrected "
        f"**{whole['corrected']:.3f}** ({_versus(whole['corrected'], whole['baseline'])}). "
        f"{int(whole['n']):,} forecasts scored."
    ]
    days = accuracy.first_and_last_day(errors)
    if days is not None:
        for label, day in zip(("First 24 hours", "Last 24 hours"), days):
            lines.append(
                f"**{label}:** model {_versus(day['model'], day['baseline'])}, "
                f"corrected {_versus(day['corrected'], day['baseline'])}."
            )
    return "\n\n".join(lines)


def _add_zero_line(figure: go.Figure, times: pd.Series) -> None:
    """Draws the baseline as a labelled zero line over the given times."""
    figure.add_scatter(
        x=[times.min(), times.max()], y=[0, 0], mode="lines", name="Baseline (lower is better)",
        line={"color": SERIES_COLORS["baseline"], "width": 2, "dash": "dash"}, hoverinfo="skip",
    )


def _mark_method_changes(figure: go.Figure, times: pd.Series) -> None:
    """Marks METHOD_CHANGES within the given times (live data only)."""
    if IS_SIMULATION:
        return
    for moment, label in METHOD_CHANGES.items():
        time = pd.Timestamp(moment, tz=queries.LOCAL_TZ)
        if times.min() < time < times.max():
            figure.add_shape(
                type="line", x0=time, x1=time, y0=0, y1=1, yref="paper", line={"color": "#52514e", "dash": "dot"}
            )
            figure.add_annotation(
                x=time, y=1, yref="paper", text=label, showarrow=False, xanchor="left", xshift=4, yanchor="top"
            )


def trend_chart(errors: pd.DataFrame) -> go.Figure | None:
    """Plots the model and corrected errors relative to the baseline.

    Args:
        errors: Selected rows of queries.forecast_errors().

    Returns:
        A line chart with the baseline as the zero line, or None without data.
    """
    if errors.empty:
        return None
    trend = accuracy.versus_baseline(errors)
    if trend.empty:
        return None
    figure = go.Figure()
    for name in ("model", "corrected"):
        figure.add_scatter(
            x=trend["time"], y=trend[name], mode="lines", name=FORECAST_LABELS[name],
            line={"color": SERIES_COLORS[name], "width": 2}, hovertemplate="%{y:+.1f}%",
        )
    _add_zero_line(figure, trend["time"])
    _mark_method_changes(figure, trend["time"])
    figure.update_layout(yaxis={"title": "Error versus baseline", "ticksuffix": "%", "zeroline": False})
    return _style(figure, 340)


def predicted_actual_chart(errors: pd.DataFrame) -> go.Figure | None:
    """Plots the bikes predicted one hour earlier against the bikes observed.

    Args:
        errors: Selected rows of queries.forecast_errors().

    Returns:
        A line chart, or None without data.
    """
    if errors.empty:
        return None
    totals = accuracy.predicted_and_actual(errors)
    figure = go.Figure()
    for column, label, color in (
        ("pred_baseline", "Baseline, predicted 1 h earlier", SERIES_COLORS["baseline"]),
        ("pred_corrected", "Corrected, predicted 1 h earlier", SERIES_COLORS["corrected"]),
        ("actual", "Actual", "#0b0b0b"),
    ):
        figure.add_scatter(
            x=totals["time"], y=totals[column], mode="lines", name=label,
            line={"color": color, "width": 2}, hovertemplate="%{y:,.0f} bikes",
        )
    figure.update_layout(yaxis_title="Bikes docked (total)")
    return _style(figure, 340)


def accuracy_chart(errors: pd.DataFrame) -> go.Figure | None:
    """Plots each forecast type's error per hour.

    Args:
        errors: Selected rows of queries.forecast_errors().

    Returns:
        A line chart, or None without data.
    """
    if errors.empty:
        return None
    hourly = accuracy.by_hour(errors)
    long = hourly.melt(id_vars="hour", value_vars=list(SERIES_COLORS), var_name="forecast", value_name="error")
    figure = px.line(
        long,
        x="hour",
        y="error",
        color="forecast",
        color_discrete_map=SERIES_COLORS,
        labels={"hour": "", "error": "Mean absolute error (bikes)"},
    )
    return _style(figure)


def area_error_chart(errors: pd.DataFrame) -> go.Figure | None:
    """Compares each forecast type's error by area.

    Args:
        errors: Selected rows of queries.forecast_errors().

    Returns:
        A grouped bar chart, or None without data.
    """
    if errors.empty:
        return None
    long = accuracy.by_area(errors).melt(id_vars="area", var_name="forecast", value_name="error")
    figure = px.bar(
        long,
        x="area",
        y="error",
        color="forecast",
        barmode="group",
        color_discrete_map=SERIES_COLORS,
        labels={"area": "", "error": "Mean absolute error (bikes)"},
    )
    figure.update_layout(bargap=0.25, bargroupgap=0.05)
    return _style(figure, 340)


def trust_table(area: str = ALL_AREAS) -> tuple[str, pd.DataFrame]:
    """Shows which forecast the correction uses at each station now.

    Args:
        area: An area name, or ALL_AREAS.

    Returns:
        A tuple (Markdown summary, one row per station, biggest difference
        between model and baseline first).
    """
    trust = filter_area(queries.station_trust(), area)
    if trust.empty:
        return "", pd.DataFrame()
    table = trust.assign(
        forecast_used=trust["trusted"].map({True: "Model", False: "Baseline"}),
        baseline_error=trust["baseline"].round(2),
        model_error=trust["model"].round(2),
        difference=(trust["model"] - trust["baseline"]).round(2),
    )
    table = table.sort_values("difference", key=abs, ascending=False)
    summary = (
        f"**Right now** the model is used at **{int(trust['trusted'].sum())}** of {len(trust)} stations and the "
        "baseline at the others, based on each station's scores of the last 24 hours."
    )
    return summary, table[list(TRUST_HEADERS)].rename(columns=TRUST_HEADERS)


def training_chart() -> go.Figure | None:
    """Plots the model's held-out error of each training run versus the baseline.

    The held-out data of a run is the newest fifth of its history, which the
    model has not seen.

    Returns:
        A line chart with the baseline as the zero line, or None before the
        first training run.
    """
    runs = queries.model_history().dropna(subset=["mae_model", "mae_baseline"])
    runs = runs[runs["mae_baseline"] > 0]
    if runs.empty:
        return None
    figure = go.Figure(
        go.Scatter(
            x=runs["trained_at"], y=(runs["mae_model"] / runs["mae_baseline"] - 1) * 100,
            mode="lines+markers", name=FORECAST_LABELS["model"], line={"color": SERIES_COLORS["model"], "width": 2},
            marker={"size": 5},
            customdata=runs[["n_train", "mae_model", "mae_baseline"]],
            hovertemplate="%{y:+.1f}% (model %{customdata[1]:.3f}, baseline %{customdata[2]:.3f} bikes)"
                          "<br>trained on %{customdata[0]:,} examples<extra></extra>",
        )
    )
    _add_zero_line(figure, runs["trained_at"])
    _mark_method_changes(figure, runs["trained_at"])
    figure.update_layout(yaxis={"title": "Model error versus baseline", "ticksuffix": "%", "zeroline": False})
    return _style(figure, 300)


def daily_chart() -> go.Figure | None:
    """Plots each forecast type's error per day since collection began.

    Reads the daily summary, which is kept after the raw forecasts are
    deleted, so this is the long-term record.

    Returns:
        A line chart, or None before the first full day is summarised.
    """
    daily = summary.load_daily()
    if daily.empty:
        return None
    long = daily.rename(columns=lambda c: c.removeprefix("mae_")).melt(
        id_vars="day", value_vars=list(SERIES_COLORS), var_name="forecast", value_name="error"
    )
    figure = px.line(
        long,
        x="day",
        y="error",
        color="forecast",
        markers=True,
        color_discrete_map=SERIES_COLORS,
        labels={"day": "", "error": "Mean absolute error (bikes)"},
    )
    return _style(figure, 300)


# ------------------------------------------------------------- Station Explorer


def station_chart(
    station_name: str, window: str = "Last 24 hours", shown: list[str] | None = None
) -> tuple[str, go.Figure | None]:
    """Plots one station's bikes with the forecasts made one hour earlier.

    Args:
        station_name: The station picked in the dropdown.
        window: A key of HISTORY_WINDOWS.
        shown: The forecasts to draw (values of FORECAST_LABELS). None draws
            the corrected forecast.

    Returns:
        A tuple (Markdown on which forecast this station uses, line-and-marker
        chart). The chart is None if the station is unknown.
    """
    info = features.load_stations()
    match = info[info["name"] == station_name]
    if match.empty:
        return "", None
    station_id = match["station_id"].iloc[0]
    history, forecasts = queries.station_history(station_id, HISTORY_WINDOWS[window])
    figure = go.Figure()
    figure.add_scatter(
        x=history.get("time"), y=history.get("num_bikes"), mode="lines",
        name="Actual bikes", line={"color": "#0b0b0b", "width": 2},
    )
    for name, label in FORECAST_LABELS.items():
        if forecasts.empty or label not in ([FORECAST_LABELS["corrected"]] if shown is None else shown):
            continue
        figure.add_scatter(
            x=forecasts["time"], y=forecasts[f"pred_{name}"], mode="markers",
            name=f"{label}, made 1 h earlier", marker={"color": SERIES_COLORS[name], "size": 6},
        )
    figure.add_hline(
        y=match["capacity"].iloc[0], line_dash="dot", line_color="#8a8984",
        annotation_text="capacity",
    )
    figure.update_layout(yaxis_title="Bikes at station", yaxis_rangemode="tozero")
    return station_trust_note(station_id), _style(figure, 420)


def station_trust_note(station_id: str) -> str:
    """Words which forecast a station uses now, and why."""
    trust = queries.station_trust()
    row = trust[trust["station_id"] == station_id] if not trust.empty else trust
    if row.empty:
        return NO_FORECAST_MESSAGE
    row = row.iloc[0]
    used, reason = ("model", "lower") if row["trusted"] else ("baseline", "not lower")
    return (
        f"**This station uses the {used} now:** over the last 24 hours the model's error was "
        f"**{row['model']:.2f}** bikes, {reason} than the baseline's **{row['baseline']:.2f}**."
    )


# -------------------------------------------------------------- Demand Patterns


def fill_heatmap() -> go.Figure | None:
    """Shows the average fill level of each area at each hour of the day.

    Returns:
        A heatmap, or None without data.
    """
    pivot = queries.fill_by_area_hour()
    if pivot.empty:
        return None
    figure = px.imshow(
        pivot.round(0),
        color_continuous_scale="Blues",
        range_color=(0, 100),
        aspect="auto",
        labels={"x": "Hour of day (Vancouver)", "y": "", "color": "Full (%)"},
        text_auto=True,
    )
    figure.update_xaxes(dtick=1)
    figure.update_layout(height=380, margin={"l": 20, "r": 20, "t": 44, "b": 40}, coloraxis_colorbar=PERCENT_COLORBAR)
    return figure


FLOW_PERIODS = {"Morning": (7, 10), "Evening": (16, 19)}
# Diverging: red loses bikes, blue gains them, grey is balanced.
FLOW_SCALE = [[0, "#e34948"], [0.5, "#c3c2b7"], [1, "#2a78d6"]]
FLOW_NOTE = (
    "**Where bikes leave and arrive on weekdays, last 7 days.** Red stations lose bikes, "
    "blue ones gain them; larger dots move more. Changes come from snapshots 10 minutes "
    "apart, so a pickup and a return in between cancel out: read the numbers as a lower "
    f"bound. Jumps of {queries.VAN_JUMP} or more bikes are left out as likely van moves."
)


def flow_by_period(flows: pd.DataFrame, period: str) -> pd.DataFrame:
    """Sums each station's net flow over one period of the day.

    Args:
        flows: Output of queries.weekday_flows().
        period: A key of FLOW_PERIODS.

    Returns:
        One row per station with a change in the period: name, area, lat, lon
        and net (bikes gained per weekday).
    """
    start, end = FLOW_PERIODS[period]
    chosen = flows[(flows["local_hour"] >= start) & (flows["local_hour"] < end)]
    return chosen.groupby(["name", "area", "lat", "lon"], as_index=False)["net"].sum()


def flow_map(flows: pd.DataFrame, period: str) -> go.Figure | None:
    """Maps which stations lose and gain bikes in one period of the day.

    Both periods share one colour and size scale, so they can be compared.

    Args:
        flows: Output of queries.weekday_flows().
        period: A key of FLOW_PERIODS.

    Returns:
        A Plotly map, or None without data.
    """
    if flows.empty:
        return None
    stations = flow_by_period(flows, period)
    if stations.empty:
        return None
    # The 95th percentile keeps one extreme station from washing out the rest.
    both = pd.concat([flow_by_period(flows, p)["net"].abs() for p in FLOW_PERIODS])
    limit = max(float(both.quantile(0.95)), 1.0)
    strength = stations["net"].abs().clip(upper=limit) / limit
    start, end = FLOW_PERIODS[period]
    figure = go.Figure(
        go.Scattermap(
            lat=stations["lat"], lon=stations["lon"], mode="markers",
            marker={
                "size": 6 + 10 * strength, "color": stations["net"], "colorscale": FLOW_SCALE,
                "cmin": -limit, "cmax": limit, "opacity": 0.9,
                "colorbar": {"title": {"text": "Net bikes per weekday", "side": "right"}},
            },
            text=stations["name"], customdata=stations[["area", "net"]],
            hovertemplate="%{text} (%{customdata[0]})<br>%{customdata[1]:+.1f} bikes per weekday, "
                          f"{start}:00 to {end}:00<extra></extra>",
        )
    )
    figure.update_layout(
        height=460, margin={"l": 0, "r": 0, "t": 36, "b": 0},
        map={"style": "open-street-map", "zoom": 10.6,
             "center": {"lat": config.VANCOUVER_LAT - 0.015, "lon": config.VANCOUVER_LON - 0.025}},
    )
    return figure


def flow_heatmap(flows: pd.DataFrame) -> go.Figure | None:
    """Shows the net flow of each area at each weekday hour.

    Args:
        flows: Output of queries.weekday_flows().

    Returns:
        A heatmap, or None without data.
    """
    if flows.empty:
        return None
    pivot = flows.pivot_table(index="area", columns="local_hour", values="net", aggfunc="sum")
    pivot = pivot.reindex(columns=range(24)).fillna(0)
    limit = max(float(pivot.abs().to_numpy().max()), 1.0)
    figure = px.imshow(
        pivot.round(0).astype(int),
        # A lighter midpoint than on the map, so the numbers stay readable.
        color_continuous_scale=[[0, "#e34948"], [0.5, "#f0efec"], [1, "#2a78d6"]],
        range_color=(-limit, limit),
        aspect="auto",
        labels={"x": "Hour of day (Vancouver)", "y": "", "color": "Net bikes"},
        text_auto="+d",
    )
    figure.update_xaxes(dtick=1)
    figure.update_layout(height=380, margin={"l": 20, "r": 20, "t": 44, "b": 40})
    return figure


def refresh_flows() -> tuple:
    """Recomputes the flow panels, which change too slowly for refresh_all.

    Returns:
        The morning map, the evening map and the area heatmap.
    """
    flows = queries.weekday_flows()
    return flow_map(flows, "Morning"), flow_map(flows, "Evening"), flow_heatmap(flows)


def activity_chart() -> go.Figure | None:
    """Compares network activity by hour in dry and rainy hours.

    Returns:
        A line chart, or None without data.
    """
    activity = queries.activity_by_hour()
    if activity.empty:
        return None
    figure = px.line(
        activity,
        x="local_hour",
        y="activity",
        color="weather",
        markers=True,
        color_discrete_map=WEATHER_COLORS,
        labels={"local_hour": "Hour of day (Vancouver)", "activity": "Avg. bikes changed per station, per 10 min"},
    )
    figure.update_xaxes(dtick=2)
    return _style(figure, 340)


# -------------------------------------------------------------------- Monitoring

# Status colours are reserved for health states and always paired with an
# icon and a word, so the state never depends on colour alone.
STATES = {
    "ok": {"color": "#0ca30c", "icon": "✓", "word": "OK"},
    "warn": {"color": "#fab219", "icon": "!", "word": "Check"},
    "bad": {"color": "#d03b3b", "icon": "✕", "word": "Problem"},
}
CARD_CSS = """
<style>
.mon-grid {display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:12px;}
.mon-card {border:1px solid #e3e2de; border-left:6px solid var(--state); border-radius:8px;
           padding:12px 14px; background:var(--block-background-fill, #fff);}
.mon-title {font-size:13px; opacity:.75;}
.mon-value {font-size:26px; font-weight:600; margin:2px 0;}
.mon-detail {font-size:12px; opacity:.75;}
.mon-state {font-size:12px; font-weight:600;}
</style>
"""


def _state(value: float, ok: float, warn: float, higher_is_better: bool = True) -> str:
    """Classifies a measure as ok, warn or bad against two thresholds.

    Args:
        value: The measured value.
        ok: Threshold for "ok".
        warn: Threshold for "warn"; anything beyond it is "bad".
        higher_is_better: Direction of the thresholds.

    Returns:
        "ok", "warn" or "bad".
    """
    if not higher_is_better:
        value, ok, warn = -value, -ok, -warn
    if value >= ok:
        return "ok"
    return "warn" if value >= warn else "bad"


def _card(title: str, value: str, detail: str, state: str) -> str:
    """Renders one status tile as HTML.

    Args:
        title: What is measured.
        value: The headline number.
        detail: One line of context.
        state: A key of STATES.

    Returns:
        An HTML fragment.
    """
    s = STATES[state]
    return (
        f'<div class="mon-card" style="--state:{s["color"]}">'
        f'<div class="mon-title">{title}</div><div class="mon-value">{value}</div>'
        f'<div class="mon-state" style="color:{s["color"]}">{s["icon"]} {s["word"]}</div>'
        f'<div class="mon-detail">{detail}</div></div>'
    )


# Neon's free plan stops all writes, deletes included, at 1 GB per project
# (neon.com/docs/introduction/plans, November 2026), so the tile warns early.
STORAGE_LIMIT_GB = 1.0


def storage_card(size: pd.Series) -> str:
    """Builds the database size tile.

    Args:
        size: The row of queries.database_size().

    Returns:
        An HTML tile. On Postgres it warns when the limit is near or when rows
        outlive their retention by more than a day, meaning pruning stopped.
    """
    megabytes = size["bytes"] / 1e6
    if queries.get_engine().dialect.name != "postgresql":
        return _card("Database size", f"{megabytes:,.0f} MB", "Local SQLite file, no limit and no pruning", "ok")
    percent = megabytes / (STORAGE_LIMIT_GB * 1000) * 100
    kept = (
        ("snapshots", size["snapshot_days"], STATUS_RETENTION.days),
        ("forecasts", size["forecast_days"], PREDICTION_RETENTION.days),
    )
    detail = f"{percent:.0f}% of Neon's {STORAGE_LIMIT_GB:g} GB free limit; oldest " + ", ".join(
        f"{name} {0 if pd.isna(age) else age:.0f} d (kept {limit} d)" for name, age, limit in kept
    )
    state = _state(percent, 70, 90, higher_is_better=False)
    if state == "ok" and any(age > limit + 1 for _, age, limit in kept):
        state = "warn"
    return _card("Database size", f"{megabytes:,.0f} MB", detail, state)


def monitoring_cards() -> str:
    """Builds the status board: one tile per pipeline output.

    Returns:
        HTML with seven tiles (data freshness, completeness, stations, weather,
        model, scoring backlog, database size).
    """
    status = queries.pipeline_status().iloc[0]
    if pd.isna(status["last_snapshot"]):
        return f"<p>{EMPTY_MESSAGE}</p>"

    data_age = _minutes_ago(status["last_snapshot"])
    complete = min(status["snapshots_24h"] / 144 * 100, 100)
    cards = [
        _card(
            "Latest data", f"{data_age} min ago",
            f"Snapshot of {_local(status['last_snapshot']):%a %H:%M}; expected every 10 min",
            _state(data_age, 20, 60, higher_is_better=False),
        ),
        _card(
            "Collection, last 24 h", f"{complete:.0f}%",
            f"{int(status['snapshots_24h'])} snapshots (144 expected)",
            _state(complete, 95, 80),
        ),
        _card(
            "Stations reporting", f"{int(status['stations_reporting'])} / {int(status['stations_total'])}",
            "Stations in the latest snapshot",
            _state(status["stations_reporting"] / max(status["stations_total"], 1) * 100, 95, 80),
        ),
    ]
    if pd.isna(status["last_weather_fetch"]):
        cards.append(_card("Weather", "never", "Open-Meteo, expected hourly", "bad"))
    else:
        weather_age = _minutes_ago(status["last_weather_fetch"])
        cards.append(
            _card("Weather", f"{weather_age} min ago", "Open-Meteo, expected hourly",
                  _state(weather_age, 90, 180, higher_is_better=False))
        )
    if pd.isna(status["last_model_mae"]):
        cards.append(_card("Model error vs baseline", "not trained", "Needs about 2 hours of data", "warn"))
    else:
        gain = (1 - status["last_model_mae"] / status["last_baseline_mae"]) * 100
        run_age = _minutes_ago(status["last_model_run"])
        state = "bad" if run_age > 120 else ("ok" if gain >= -2 else "warn")
        cards.append(
            _card(
                "Model error vs baseline", f"{gain:+.1f}%",
                f"Held-out error {status['last_model_mae']:.2f} vs {status['last_baseline_mae']:.2f} "
                f"bikes (negative = worse); trained {run_age} min ago",
                state,
            )
        )
    overdue = int(status["overdue_forecasts"])
    cards.append(
        _card("Forecasts awaiting a score", f"{overdue}",
              "Due more than 15 min ago, no actual yet", _state(overdue, 0, 261, higher_is_better=False))
    )
    cards.append(storage_card(queries.database_size().iloc[0]))
    return CARD_CSS + '<div class="mon-grid">' + "".join(cards) + "</div>"


def completeness_chart() -> go.Figure | None:
    """Shows, day by day, what share of the expected snapshots was collected.

    Returns:
        A labelled bar chart of the last 7 days, or None without data.
    """
    daily = queries.daily_completeness()
    if daily.empty:
        return None
    today = daily["day"].iloc[-1]
    labels = [f"{pd.Timestamp(d):%a %d %b}" + (" (today)" if d == today else "") for d in daily["day"]]
    figure = go.Figure(
        go.Bar(
            x=labels,
            y=daily["percent"],
            text=[f"{p:.0f}%" for p in daily["percent"]],
            textposition="outside",
            customdata=daily[["snapshots", "expected"]],
            hovertemplate="%{x}<br>%{customdata[0]} snapshots (%{customdata[1]} expected)<extra></extra>",
            marker_color="#2a78d6",
            width=0.5,
        )
    )
    figure.update_layout(yaxis={"range": [0, 115], "title": "Collected (% of expected)", "ticksuffix": "%"})
    figure = _style(figure, 320)
    figure.update_layout(hovermode="closest")
    return figure


def stations_chart() -> go.Figure | None:
    """Plots how many stations reported in each snapshot over 48 hours.

    Returns:
        A line chart with the network size as reference, or None.
    """
    counts = queries.stations_per_snapshot()
    if counts.empty:
        return None
    total = int(queries.pipeline_status().iloc[0]["stations_total"])
    figure = go.Figure()
    figure.add_scatter(
        x=counts["time"], y=[total] * len(counts), mode="lines", name=f"All stations ({total})",
        line={"color": "#8a8984", "dash": "dot", "width": 2}, hoverinfo="skip",
    )
    figure.add_scatter(
        x=counts["time"], y=counts["stations"], mode="lines", name="Stations reporting",
        line={"color": "#2a78d6", "width": 2},
    )
    figure.update_layout(yaxis={"range": [0, total * 1.1], "title": "Stations"})
    return _style(figure, 300)


# ------------------------------------------------------------------ Layout


def refresh_live(area: str, show: str) -> tuple:
    """Recomputes the Live Overview for the chosen area and station state."""
    frame = filter_area(queries.overview(), area)
    return live_kpis(frame), station_map(frame, show, area), empty_full_chart(area)


def refresh_actions(area: str, risk: str, van_capacity: int, trips_available: int) -> tuple:
    """Recomputes the Next-Hour Actions tab for its filters."""
    return action_tables(queries.overview(), area, risk, van_capacity, trips_available)


def refresh_accuracy(area: str, period: str, start: str | None, end: str | None) -> tuple:
    """Recomputes the Forecast Accuracy tab for the chosen area and dates."""
    errors = accuracy.select_errors(queries.forecast_errors(), area, period, start, end)
    return (
        accuracy_headline(errors),
        trend_chart(errors),
        predicted_actual_chart(errors),
        accuracy_chart(errors),
        area_error_chart(errors),
        training_chart(),
        daily_chart(),
        *trust_table(area),
    )


def refresh_all() -> tuple:
    """Recomputes the tabs without filters.

    Returns:
        The values for Demand Patterns and Monitoring, in layout order.
    """
    return (
        fill_heatmap(),
        activity_chart(),
        monitoring_cards(),
        completeness_chart(),
        stations_chart(),
    )


def station_choices(area: str, current: str | None):
    """Limits the station dropdown to an area, keeping the choice if it is there."""
    names = sorted(filter_area(features.load_stations(), area)["name"].tolist())
    return gr.update(choices=names, value=current if current in names else (names[0] if names else None))


def build_app() -> gr.Blocks:
    """Builds the dashboard layout and wires its refresh logic.

    Returns:
        The Gradio app, ready to launch.
    """
    stations = features.load_stations()
    names = sorted(stations["name"].tolist())
    areas = [ALL_AREAS, *sorted(stations["area"].dropna().unique())]
    with gr.Blocks(title="Mobi Rebalancing Dashboard") as demo:
        gr.Markdown("# Mobi bike-share rebalancing dashboard")
        with gr.Row():
            gr.Markdown(AUDIENCE)
            gr.Markdown(DECISIONS)
        if IS_SIMULATION:
            gr.Markdown("**SIMULATION MODE:** showing synthetic data from `simulation/`, not the live network.")
        timer = gr.Timer(REFRESH_SECONDS)
        area = gr.Dropdown(
            choices=areas, value=ALL_AREAS, label="Area",
            info="Applies to Live Overview, Next-Hour Actions, Forecast Accuracy and Station Explorer.",
        )

        with gr.Tab("Live Overview") as live_tab:
            gr.Markdown("**Where is the problem now?** Dark stations are running empty, yellow ones are full.")
            show = gr.Dropdown(choices=MAP_FILTERS, value=ALL_STATIONS, label="Show on the map")
            kpis = gr.Markdown()
            map_plot = gr.Plot(label="Stations by fill level")
            empty_full_plot = gr.Plot(label="Empty and full stations, last 24 h")

        with gr.Tab("Next-Hour Actions") as actions_tab:
            with gr.Row():
                risk = gr.Dropdown(
                    choices=[ALL_RISKS, actions.EMPTY_SOON, actions.FULL_SOON], value=ALL_RISKS, label="Risk"
                )
                van_capacity = gr.Slider(
                    5, 40, value=actions.VAN_CAPACITY, step=1, label="Bikes a van carries per trip"
                )
                trips_available = gr.Slider(
                    1, MAX_TRIPS, value=DEFAULT_TRIPS, step=1, label="Van trips possible this hour"
                )
            actions_summary = gr.Markdown()
            moves_table = gr.Dataframe(
                label="Suggested van trips, most urgent first", interactive=False, wrap=True,
                column_widths=["6%", "22%", "7%", "37%", "11%", "17%"],
            )
            risk_table = gr.Dataframe(
                label="Stations at risk in the next hour, with the suggested action", interactive=False, wrap=True,
                column_widths=["17%", "15%", "8%", "8%", "7%", "7%", "10%", "28%"],
            )

        with gr.Tab("Forecast Accuracy") as accuracy_tab:
            gr.Markdown(CORRECTION_NOTE)
            with gr.Row():
                period = gr.Dropdown(choices=[*PERIODS, CUSTOM_PERIOD], value=DEFAULT_PERIOD, label="Period")
                start = gr.DateTime(label="From", include_time=False, type="string", visible=False)
                end = gr.DateTime(label="To (included)", include_time=False, type="string", visible=False)
            acc_headline = gr.Markdown()
            trend_plot = gr.Plot(label="Is it improving? Error versus the baseline over the previous 24 h")
            predicted_plot = gr.Plot(label="Predicted versus actual bikes")
            acc_plot = gr.Plot(label="Error per hour")
            area_plot = gr.Plot(label="Error by area")
            training_plot = gr.Plot(label="Every training run: model error on unseen data versus the baseline (all areas)")
            daily_plot = gr.Plot(label="Error per day since collection began (all areas)")
            trust_summary = gr.Markdown()
            trust_frame = gr.Dataframe(label="Forecast used at each station now", interactive=False)

        with gr.Tab("Station Explorer") as explorer_tab:
            gr.Markdown("**Can I trust the forecast at this station?** Dots on the line mean the forecast was right.")
            with gr.Row():
                picker = gr.Dropdown(choices=names, value=names[0] if names else None, label="Station")
                window = gr.Dropdown(choices=list(HISTORY_WINDOWS), value="Last 24 hours", label="Period")
                shown = gr.CheckboxGroup(
                    choices=list(FORECAST_LABELS.values()), value=[FORECAST_LABELS["corrected"]], label="Forecasts"
                )
            station_note = gr.Markdown()
            station_plot = gr.Plot(label="Bikes and forecasts")

        with gr.Tab("Demand Patterns") as demand_tab:
            heatmap_plot = gr.Plot(label="Average fill level by area and hour, last 7 days")
            activity_plot = gr.Plot(label="Network activity by hour: dry vs rain, last 7 days")
            gr.Markdown(FLOW_NOTE)
            with gr.Row():
                morning_plot = gr.Plot(label="Morning, 7:00 to 10:00")
                evening_plot = gr.Plot(label="Evening, 16:00 to 19:00")
            flow_plot = gr.Plot(label="Net bikes gained per area and weekday hour")

        with gr.Tab("Monitoring") as monitoring_tab:
            gr.Markdown(
                "Is the pipeline healthy? Green tiles need no action; amber and red "
                "ones say what to check. Times are Vancouver time."
            )
            status_board = gr.HTML()
            completeness_plot = gr.Plot(label="Data collected per day (100% = a snapshot every 10 minutes)")
            stations_plot = gr.Plot(label="Stations reporting per snapshot, last 48 h")

        # Each group: tabs, function, inputs, outputs. A group is recomputed on
        # load, every minute, and when one of its inputs changes.
        groups = [
            ([live_tab], refresh_live, [area, show], [kpis, map_plot, empty_full_plot]),
            (
                [actions_tab], refresh_actions, [area, risk, van_capacity, trips_available],
                [actions_summary, moves_table, risk_table],
            ),
            (
                [accuracy_tab], refresh_accuracy, [area, period, start, end],
                [
                    acc_headline, trend_plot, predicted_plot, acc_plot, area_plot, training_plot, daily_plot,
                    trust_summary, trust_frame,
                ],
            ),
            ([explorer_tab], station_chart, [picker, window, shown], [station_note, station_plot]),
            (
                [demand_tab, monitoring_tab], refresh_all, [],
                [heatmap_plot, activity_plot, status_board, completeness_plot, stations_plot],
            ),
            # The demand tab's resize is wired by the group above.
            ([], refresh_flows, [], [morning_plot, evening_plot, flow_plot]),
        ]
        for tabs, function, inputs, outputs in groups:
            demo.load(function, inputs=inputs, outputs=outputs)
            timer.tick(function, inputs=inputs, outputs=outputs, show_progress="hidden")
            for tab in tabs:
                # A plot redrawn in a hidden tab gets the wrong width.
                tab.select(None, js=RESIZE_PLOTS)
            for control in inputs:
                # Sliders refresh when released, not at every step.
                event = control.release if isinstance(control, gr.Slider) else control.change
                event(function, inputs=inputs, outputs=outputs, show_progress="minimal")
        period.change(
            lambda value: [gr.update(visible=value == CUSTOM_PERIOD)] * 2, inputs=period, outputs=[start, end]
        )
        area.change(station_choices, inputs=[area, picker], outputs=picker)
    return demo


def main() -> None:
    """Starts the web server; hosts such as Render set the PORT variable."""
    if IS_SIMULATION and not config.SIMULATION_DB.exists():
        raise SystemExit(
            "No simulation data yet. Run:\n"
            "  uv run python simulation/generate.py\n"
            "  uv run python simulation/replay.py\n"
            "or set DATABASE_URL to use live data."
        )
    build_app().launch(server_name="0.0.0.0", server_port=int(os.getenv("PORT", "7860")))


if __name__ == "__main__":
    main()
