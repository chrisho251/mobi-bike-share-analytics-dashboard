"""Gradio dashboard for Mobi's operations team, riders and the team running the pipeline.

Two parts, one per audience, and the technical detail:

* Bike inventory, for Mobi staff:
  * Right now   - stations with no bikes or no free docks, money lost today,
                  the bikes to move next, a station map and tomorrow's plan.
  * Plan ahead  - tomorrow's weather and expected riding, how rain changes
                  riding, the stations that lose the most money, weekday flows.
  * One station - one station's bikes and forecasts.
* Riding safely, for riders: next-hour weather and air-quality warnings for
  each area, allergy trees in flower near each station, bike routes and
  sights on the map.
* Plan a ride, for riders: routes between two stations compared by bike
  routes, busy streets, allergy trees in flower and sights.
* Admin - pipeline health and forecast accuracy.

Run with: uv run --extra app python -m mobi.app
"""

import calendar
import html
import logging
import math
import os
from functools import cache, wraps

import gradio as gr
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import requests
from plotly.subplots import make_subplots
from sqlalchemy.exc import SQLAlchemyError

from mobi import accuracy, actions, allergy, citydata, config, forecast, planning, queries, routes, safety
from mobi.accuracy import ALL_AREAS, CUSTOM_PERIOD, PERIODS
from mobi.ingest import utcnow
from mobi.pipeline import PREDICTION_RETENTION, STATUS_RETENTION

logger = logging.getLogger("app")

REFRESH_SECONDS = 60
MAX_TRIPS = 25
DEFAULT_TRIPS = 10
# Van loads listed on the "Right now" screen; the full list is one click away.
NEXT_TRIPS_SHOWN = 5
DEFAULT_PERIOD = "Last 7 days"
ALL_STATIONS = "All stations"
EMPTY_NOW = "No bikes"
FULL_NOW = "No free docks"
AT_RISK = "Running out soon"
MAP_FILTERS = [ALL_STATIONS, EMPTY_NOW, FULL_NOW, AT_RISK]
ALL_RISKS = "Both problems"
# The action rules' risk labels, in plain words for riders and staff alike.
RISK_WORDS = {actions.EMPTY_SOON: "Running out of bikes", actions.FULL_SOON: "Running out of docks"}
REASON_WORDS = {
    actions.EMPTY_SOON: "Refills a station about to run out of bikes",
    actions.FULL_SOON: "Frees docks at a station about to fill up",
}
# Short words and colour of each reason, shown as chips under a van trip.
REASON_CHIPS = {
    actions.EMPTY_SOON: ("Refills an emptying station", "mb-chip-red"),
    actions.FULL_SOON: ("Frees a filling station", "mb-chip-blue"),
}
HISTORY_WINDOWS = {"Last 24 hours": 24, "Last 3 days": 72, "Last 7 days": 168}
TRIP_HEADERS = {
    "trip": "Van load", "pickup": "Pick up at", "bikes": "Bikes", "drop_offs": "Drop off at (bikes)",
    "farthest_km": "Longest drive (km)", "reason": "Why",
}
RISK_HEADERS = {
    "station": "Station", "area": "Area", "bikes_now": "Bikes now", "forecast_bikes": "Bikes in 1 hour (forecast)",
    "capacity": "Docks in total", "forecast_full_pct": "How full in 1 hour (%)", "risk": "Problem",
    "action": "What to do",
}
TRUST_HEADERS = {
    "name": "Station", "area": "Area", "forecast_used": "Forecast used", "baseline_error": "Baseline error",
    "model_error": "Model error", "difference": "Difference",
}
LOSS_HEADERS = {
    "name": "Station", "area": "Area", "lost_fares": "Money lost (CAD)", "empty_hours": "Hours with no bikes",
    "full_hours": "Hours with no free docks", "pickups_per_hour": "Rentals per hour when it has bikes",
}
LOSS_STATIONS_SHOWN = 20
FORECAST_LABELS = {"baseline": "Baseline (no change)", "model": "Model", "corrected": "Corrected"}
IS_SIMULATION = config.is_simulation()

RESIZE_PLOTS = "() => { setTimeout(() => window.dispatchEvent(new Event('resize')), 200); }"
# Changes to the method itself, shown on the live trend so that they are not
# mistaken for the model learning.
METHOD_CHANGES = {"2026-11-23 21:45": "model redesigned"}

CORRECTION_NOTE = """**How the forecast corrects itself.** Every 10 minutes, three forecasts of the bikes
one hour ahead are stored for every station:

1. The **baseline** says nothing will change. It is hard to beat, because most stations do not change in an hour.
2. The **model** (gradient-boosted trees) is retrained once a day on the last 4 weeks of data.
3. The **corrected** forecast uses the model only at stations where it beat the baseline over the last 24 hours.

One hour later the real count is stored next to each forecast. Those errors decide which
forecast every station uses next, so a station where the model keeps failing goes back to
the baseline without anyone stepping in."""
LOSS_NOTE = (
    "**How money lost is estimated.** A station's rentals per hour are counted while it has bikes. "
    "Multiplied by the hours it stood empty, that gives the rentals it missed, priced at the "
    f"${planning.FARE_CAD:.0f} CAD minimum fare. Snapshots are 10 minutes apart and miss some trips, "
    "so read the amounts as a lower bound."
)

# Palette: slate text, orange for money and action, blue for rain and full docks.
INK = "#13293d"
MUTED = "#5b6b79"
ORANGE = "#f26b38"
BLUE = "#3e7cb1"
YELLOW = "#f4b942"
# Forecast colours are fixed per series: the baseline is a neutral reference.
SERIES_COLORS = {"baseline": "#8a99a6", "model": BLUE, "corrected": ORANGE}
WEATHER_COLORS = {"Dry": YELLOW, "Rain": BLUE}
# Station states on the map, from no bike to no dock.
STATE_COLORS = {
    "No bikes": "#d64545",
    "Few bikes": "#f2994a",
    "OK": "#a7b4bf",
    "Few free docks": "#7fa7d6",
    "No free docks": "#2f5f9e",
}
BIKES_INTRO = (
    '<div class="mb-intro"><b>For Mobi staff.</b> Which stations have run out of bikes or docks, which will in '
    "the next hour, and the bikes to move. Mobi's crews move bikes by van, from stations that are filling up "
    "to stations that are running out.</div>"
)
SAFETY_INTRO = (
    '<div class="mb-intro"><b>For riders.</b> Is it safe to ride in the next hour, and what to watch out for. '
    "Warnings come from the weather and air-quality forecasts for each area of the city. For hay fever, see "
    "which allergy trees are in flower and how many grow near each station.</div>"
)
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
        font={"family": "Inter, system-ui, sans-serif", "color": INK, "size": 15},
        margin={"l": 60, "r": 20, "t": 56, "b": 40},
        legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 1, "xanchor": "right", "title_text": ""},
        hovermode="x unified",
    )
    figure.update_xaxes(gridcolor="#eef1f4")
    figure.update_yaxes(gridcolor="#eef1f4")
    return figure


def _two_decimals(table: pd.DataFrame, columns: list[str]):
    """Shows the given columns with two decimals; the values stay numeric for sorting.

    Args:
        table: The table to display.
        columns: Names of the columns to format.

    Returns:
        A pandas Styler, or the table itself when it is empty.
    """
    if table.empty:
        return table
    return table.style.format("{:.2f}", subset=[c for c in columns if c in table.columns])


def _local(timestamp) -> pd.Timestamp:
    """Converts a naive UTC timestamp to Vancouver time."""
    return pd.Timestamp(timestamp).tz_localize("UTC").tz_convert(queries.LOCAL_TZ)


def _minutes_ago(timestamp) -> int:
    """Returns how many minutes before now a naive UTC timestamp is."""
    return int((utcnow() - pd.Timestamp(timestamp)).total_seconds() // 60)


def _money(value: float) -> str:
    """Formats Canadian dollars without cents, e.g. $1,240 CAD."""
    return f"${value:,.0f} CAD"


def filter_area(frame: pd.DataFrame, area: str) -> pd.DataFrame:
    """Keeps the stations of one area, or all for ALL_AREAS."""
    if frame.empty or area == ALL_AREAS:
        return frame
    return frame[frame["area"] == area]


# ------------------------------------------------------------------------ Today


def station_state(frame: pd.DataFrame) -> pd.Series:
    """Labels each station with a key of STATE_COLORS.

    Args:
        frame: Output of queries.overview().

    Returns:
        A series aligned with frame. "Nearly" uses the same thresholds as the
        action rules.
    """
    fill = frame["fill_ratio"].fillna(0.5)
    state = pd.Series("OK", index=frame.index)
    state[fill <= actions.SHORT_FILL] = "Few bikes"
    state[fill >= actions.FULL_FILL] = "Few free docks"
    state[frame["num_bikes"] == 0] = "No bikes"
    state[frame["num_docks"] == 0] = "No free docks"
    return state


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


def map_view(frame: pd.DataFrame, area: str, width: int = 720, height: int = 480) -> dict:
    """Returns a map centre and zoom that fit every station of the frame.

    Args:
        frame: Stations with lat and lon.
        area: The area shown; kept for callers, the extent decides the view.
        width: Approximate width of the map in pixels.
        height: Height of the map in pixels.

    Returns:
        A dict with center and zoom for a Plotly map layout.
    """
    if frame.empty:
        return {"center": {"lat": config.VANCOUVER_LAT, "lon": config.VANCOUVER_LON}, "zoom": 12}
    lat0, lat1 = frame["lat"].min(), frame["lat"].max()
    lon0, lon1 = frame["lon"].min(), frame["lon"].max()
    # Web Mercator as MapLibre draws it: at zoom 0 a 512 px tile spans 360
    # degrees of longitude; latitude spans shrink by cos(latitude). 5 %
    # padding on each side.
    lon_span = max(lon1 - lon0, 0.005) * 1.1
    lat_span = max(lat1 - lat0, 0.005) * 1.1 / math.cos(math.radians((lat0 + lat1) / 2))
    zoom = min(math.log2(360 * width / (512 * lon_span)), math.log2(360 * height / (512 * lat_span)), 14.0)
    return {"center": {"lat": (lat0 + lat1) / 2, "lon": (lon0 + lon1) / 2}, "zoom": float(zoom)}


def station_map(frame: pd.DataFrame, show: str = ALL_STATIONS, area: str = ALL_AREAS) -> go.Figure | None:
    """Draws the stations on a map, coloured by their state.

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
    layout = {"height": 480, "margin": {"l": 0, "r": 0, "t": 0, "b": 0}, "map": {"style": "carto-positron", **view}}
    if frame.empty:
        # An empty frame has nothing to colour: keep the bare map with a note.
        figure = go.Figure(go.Scattermap())
        figure.update_layout(**layout)
        figure.add_annotation(
            text=f"No station matches \"{show}\" right now", showarrow=False, x=0.5, y=0.95,
            xref="paper", yref="paper", bgcolor="white", font={"size": 14, "color": INK},
        )
        return figure
    frame = frame.assign(state=station_state(frame))
    figure = px.scatter_map(
        frame,
        lat="lat",
        lon="lon",
        color="state",
        color_discrete_map=STATE_COLORS,
        category_orders={"state": list(STATE_COLORS)},
        hover_name="name",
        hover_data={
            "num_bikes": True, "num_docks": True, "pred_corrected": ":.0f", "area": True,
            "state": False, "lat": False, "lon": False,
        },
        labels={"num_bikes": "Bikes", "num_docks": "Free docks", "pred_corrected": "Bikes in 1 hour", "area": "Area"},
    )
    figure.update_traces(marker={"size": 13, "opacity": 0.9})
    figure.update_layout(
        **layout,
        legend={"orientation": "h", "y": 0.01, "x": 0.01, "bgcolor": "rgba(255,255,255,0.85)", "title_text": ""},
        font={"family": "Inter, system-ui, sans-serif", "color": INK, "size": 14},
    )
    return figure


def plan_next_hour(
    frame: pd.DataFrame, area: str, risk: str, van_capacity: int
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Runs the action rules on the latest forecast for one area.

    Args:
        frame: Output of queries.overview().
        area: An area name, or ALL_AREAS.
        risk: A risk label of actions, or ALL_RISKS.
        van_capacity: Bikes one van carries per trip.

    Returns:
        A tuple (stations at risk with their action, moves, every van trip in
        order of urgency). All empty without a forecast.
    """
    if frame.empty or frame["pred_corrected"].isna().all():
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame(columns=actions.TRIP_COLUMNS)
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
    return risks, moves, actions.plan_trips(moves, int(van_capacity))


def problem_summary(risks: pd.DataFrame, trips: pd.DataFrame, moves: pd.DataFrame, target: pd.Timestamp) -> str:
    """Words the problem and what the chosen trips achieve.

    Args:
        risks: Output of actions.suggest_actions(), filtered.
        trips: Output of actions.plan_trips(), limited to the trips available.
        moves: The filtered moves behind all trips.
        target: The Vancouver time the forecast is for.

    Returns:
        Markdown with the problem, the coverage of the trips and what is left.
    """
    if risks.empty:
        return f"**By {target:%H:%M}** no station here is expected to run out. Nothing to move."
    counts = risks["risk"].value_counts()
    stuck = int(risks["action"].str.startswith("No ").sum())
    lines = [
        f"**By {target:%H:%M}**, **{counts.get(actions.EMPTY_SOON, 0)}** stations are expected to run low on "
        f"bikes and **{counts.get(actions.FULL_SOON, 0)}** to run out of free docks."
    ]
    if trips.empty:
        lines.append(f"No station within {actions.MAX_KM:g} km can give or take the bikes they need.")
    else:
        lines.append(
            f"The **{len(trips)}** most urgent van loads move **{int(trips['bikes'].sum())}** of the "
            f"**{int(moves['bikes'].sum())}** bikes that need moving."
        )
    if stuck:
        lines.append(
            f"**{stuck}** stations have no station within {actions.MAX_KM:g} km to help "
            "(see \"What to do\"): bring bikes from farther away, or point riders to a station nearby."
        )
    return "\n\n".join(lines)


def header_html(frame: pd.DataFrame, message: str = EMPTY_MESSAGE) -> str:
    """Builds the page header: title and how fresh the data is.

    Args:
        frame: Output of queries.overview().
        message: What to say when frame is empty.

    Returns:
        An HTML fragment.
    """
    if frame.empty:
        fresh = message
    else:
        latest = frame["snapshot_time"].iloc[0]
        fresh = (
            f"Data from <b>{_local(latest):%a %d %b, %H:%M}</b> ({_minutes_ago(latest)} min ago) · "
            f"{len(frame)} stations · updates every 10 minutes"
        )
    badges = '<span class="mb-badge">Prototype</span>'
    if IS_SIMULATION:
        badges += '<span class="mb-badge mb-badge-sim">Simulated data</span>'
    return (
        '<div class="mb-header"><div class="mb-brand"><span class="mb-logo">🚲</span>'
        f'<div><div class="mb-title">Vancouver bike share {badges}</div>'
        '<div class="mb-tagline">Bikes where riders need them, and safe riding in any weather</div>'
        f'<div class="mb-sub">{fresh}</div></div></div></div>'
    )


DB_UNAVAILABLE = (
    "Live bike data cannot be reached right now; it is retried every minute. "
    "The riding-safety warnings still work."
)


def refresh_header() -> str:
    """Builds the header, saying so when the database cannot be reached."""
    try:
        return header_html(queries.overview())
    except SQLAlchemyError:
        logger.exception("database unavailable")
        return header_html(pd.DataFrame(), DB_UNAVAILABLE)


def _guarded(function, outputs: int):
    """Keeps a panel as it is when the database cannot be reached.

    Without this, a database outage shows an error in every panel each minute.

    Args:
        function: A refresh function.
        outputs: How many components it updates.

    Returns:
        The function, returning gr.skip() for every output on a database error.
    """

    @wraps(function)
    def run(*args):
        try:
            return function(*args)
        except SQLAlchemyError:
            logger.exception("%s: database unavailable", function.__name__)
            return gr.skip() if outputs == 1 else tuple(gr.skip() for _ in range(outputs))

    return run


def _kpi(label: str, value: str, detail: str, tone: str = "") -> str:
    """Renders one headline number as an HTML card."""
    return (
        f'<div class="mb-kpi {tone}"><div class="mb-kpi-label">{label}</div>'
        f'<div class="mb-kpi-value">{value}</div><div class="mb-kpi-detail">{detail}</div></div>'
    )


def kpi_cards(frame: pd.DataFrame, trips: pd.DataFrame, area: str) -> str:
    """Builds the four headline numbers of the "Right now" screen.

    Args:
        frame: Output of queries.overview(), filtered to the area.
        trips: Every van trip planned for the next hour in the area.
        area: An area name, or ALL_AREAS.

    Returns:
        HTML with stations without bikes, without docks, money lost today and bikes to move.
    """
    if frame.empty:
        return f"<p>{EMPTY_MESSAGE}</p>"
    lost = filter_area(queries.losses_today(), area)
    lost_value = _money(lost["lost_fares"].sum()) if not lost.empty else "n/a"
    bikes = int(trips["bikes"].sum()) if not trips.empty else 0
    loads = f"{len(trips)} van load{'s' if len(trips) != 1 else ''}"
    cards = [
        _kpi("No bikes", f"{int((frame['num_bikes'] == 0).sum())}", "stations where riders can't rent", "mb-red"),
        _kpi("No free docks", f"{int((frame['num_docks'] == 0).sum())}", "stations where riders can't return",
             "mb-blue"),
        _kpi("Money lost today", lost_value, "rentals missed at empty stations since midnight (at least)",
             "mb-orange"),
        _kpi("Bikes to move", f"{bikes}", f"in the next hour, {loads}" if bikes else "nothing to move next hour"),
    ]
    return '<div class="mb-kpis">' + "".join(cards) + "</div>"


def plain_reason(reason: str) -> str:
    """Words a trip's reason, e.g. "Empty soon + Full soon", for people outside the team."""
    return "; ".join(REASON_WORDS.get(part, part) for part in reason.split(" + "))


def next_trips_html(trips: pd.DataFrame, shown: int = NEXT_TRIPS_SHOWN) -> str:
    """Lists the most urgent van trips in plain words.

    Args:
        trips: Every van trip, most urgent first.
        shown: How many trips to list.

    Returns:
        An HTML card.
    """
    title = '<div class="mb-card-title">Move these bikes next</div>'
    if trips.empty:
        return f'<div class="mb-card">{title}<p class="mb-muted">No bikes need moving in the next hour.</p></div>'
    items = []
    for trip in trips.head(shown).itertuples():
        chips = "".join(
            f'<span class="mb-chip {REASON_CHIPS[part][1]}">{REASON_CHIPS[part][0]}</span>'
            for part in trip.reason.split(" + ")
            if part in REASON_CHIPS
        )
        items.append(
            f'<li><div class="mb-trip">Take <b>{trip.bikes} bike{"s" if trip.bikes != 1 else ""}</b> from '
            f'<b>{html.escape(trip.pickup)}</b></div>'
            f'<div class="mb-trip-to">to {html.escape(trip.drop_offs)}</div>'
            f'<div class="mb-chips">{chips}</div></li>'
        )
    more = (
        f'<p class="mb-muted">{len(trips) - shown} more van loads under "Full list of bike moves".</p>'
        if len(trips) > shown
        else ""
    )
    return f'<div class="mb-card">{title}<ol class="mb-trips">{"".join(items)}</ol>{more}</div>'


def tomorrow_html() -> str:
    """Builds tomorrow's plan from the weather forecast and the measured rain effect.

    Returns:
        An HTML card with the headline, the plan and how the rain effect was measured.
    """
    day, hours = queries.weather_for_day(1)
    title = '<div class="mb-card-title">Tomorrow\'s plan</div>'
    if day is None:
        return f'<div class="mb-card mb-plan">{title}<p class="mb-muted">{EMPTY_MESSAGE}</p></div>'
    headline, lines = planning.tomorrow_plan(hours, queries.rain_effects(), day)
    rain = int(hours["rain"].sum()) if not hours.empty else 0
    icon = "🌧️" if rain else "☀️"
    items = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
    note = (
        f"Rain effect measured from {queries.rainy_hours()} rainy hours in the last 14 days. "
        "See Plan ahead for the detail."
    )
    return (
        f'<div class="mb-card mb-plan">{title}<div class="mb-plan-head">{icon} {html.escape(headline)}</div>'
        f'<ul class="mb-plan-list">{items}</ul><p class="mb-note">{note}</p></div>'
    )


def refresh_today(area: str, show: str, risk: str, van_capacity: int, trips_available: int) -> tuple:
    """Recomputes the "Right now" tab.

    Args:
        area: An area name, or ALL_AREAS.
        show: One of MAP_FILTERS.
        risk: A risk label of actions, or ALL_RISKS (the trip table only).
        van_capacity: Bikes one van carries per trip.
        trips_available: How many trips the vans can make this hour.

    Returns:
        Headline cards, map, next trips, tomorrow's plan, the summary and both
        tables of "All trips and settings".
    """
    frame = queries.overview()
    local = filter_area(frame, area)
    _, _, all_trips = plan_next_hour(frame, area, ALL_RISKS, van_capacity)
    risks, moves, trips = plan_next_hour(frame, area, risk, van_capacity)
    trips = trips.head(int(trips_available))
    if risks.empty and trips.empty and (frame.empty or frame["pred_corrected"].isna().all()):
        summary = "No forecast yet."
    else:
        summary = problem_summary(risks, trips, moves, _local(frame["target_time"].dropna().iloc[0]))
    if not trips.empty:
        trips = trips.assign(reason=trips["reason"].map(plain_reason))
    if not risks.empty:
        risks = risks.assign(risk=risks["risk"].map(RISK_WORDS))
    table = _two_decimals(trips.rename(columns=TRIP_HEADERS), [TRIP_HEADERS["farthest_km"]])
    return (
        kpi_cards(local, all_trips, area),
        station_map(local, show, area),
        next_trips_html(all_trips),
        tomorrow_html(),
        summary,
        table,
        risks.rename(columns=RISK_HEADERS),
    )


# ------------------------------------------------------------------- Plan Ahead


def tomorrow_chart() -> go.Figure | None:
    """Plots tomorrow's rain by hour with the riding expected from it.

    Returns:
        Bars of rain (mm) and a line of expected riding as a percentage of a
        dry day, or None without a forecast.
    """
    day, hours = queries.weather_for_day(1)
    if day is None or hours.empty:
        return None
    expected = planning.expected_riding(hours, queries.rain_effects())
    figure = make_subplots(specs=[[{"secondary_y": True}]])
    figure.add_bar(
        x=hours["hour"], y=hours["precipitation"], name="Rain (mm)", marker_color=BLUE, opacity=0.75,
        hovertemplate="%{y:.1f} mm<extra></extra>",
    )
    figure.add_scatter(
        x=expected.index, y=expected.values, name="Expected riding (dry day = 100)", mode="lines+markers",
        line={"color": ORANGE, "width": 3}, marker={"size": 5}, secondary_y=True,
        hovertemplate="%{y:.0f}<extra></extra>",
    )
    figure.update_layout(title={"text": f"{day:%A} {day.day} {day:%b}", "font": {"size": 14}, "x": 0.01})
    figure.update_xaxes(title_text="Hour of day (Vancouver)", dtick=2, range=[-0.5, 23.5])
    figure.update_yaxes(title_text="Rain (mm per hour)", rangemode="tozero", secondary_y=False)
    figure.update_yaxes(title_text="Expected riding", range=[0, 130], secondary_y=True, showgrid=False)
    _style(figure, 340)
    figure.update_layout(margin={"l": 50, "r": 50, "t": 50, "b": 40})
    return figure


def rain_effect_chart() -> go.Figure | None:
    """Compares riding in dry and rainy hours for each part of the day.

    Returns:
        A grouped bar chart indexed to dry hours = 100, or None without data.
    """
    effects = queries.rain_effects()
    if effects.empty or effects["dry"].isna().all():
        return None
    rain = (100 + effects["change"]).round(0)
    labels = [
        f"{w}<br>{s}:00 to {e}:00" for w, (s, e) in planning.WINDOWS.items()
    ]
    figure = go.Figure()
    figure.add_bar(x=labels, y=[100] * len(labels), name="Dry hour", marker_color=YELLOW, text=[100] * len(labels))
    figure.add_bar(
        x=labels, y=rain, name="Rainy hour", marker_color=BLUE,
        text=[f"{v:.0f}" if pd.notna(v) else "too few" for v in rain],
        customdata=effects["rain_hours"], hovertemplate="%{y:.0f} (from %{customdata} hours of the day with rain)<extra></extra>",
    )
    figure.update_traces(textposition="outside")
    figure.update_layout(barmode="group", yaxis={"title": "Riding, dry hour = 100", "range": [0, 160]}, bargap=0.3)
    figure = _style(figure, 340)
    figure.update_layout(hovermode="closest")
    return figure


def loss_table(area: str = ALL_AREAS) -> tuple[str, pd.DataFrame]:
    """Ranks stations by the fares they lost over the last 7 days.

    Args:
        area: An area name, or ALL_AREAS.

    Returns:
        A tuple (Markdown summary, the top LOSS_STATIONS_SHOWN stations).
    """
    losses = filter_area(queries.station_losses(), area)
    if losses.empty:
        return EMPTY_MESSAGE, pd.DataFrame()
    total = losses["lost_fares"].sum()
    top = losses.head(LOSS_STATIONS_SHOWN)
    share = top["lost_fares"].sum() / total * 100 if total > 0 else 0
    summary = (
        f"**About {_money(total)} lost to missed rentals over the last 7 days** "
        f"({_money(total / 7 * 365)} a year at this rate). The {len(top)} stations below account for "
        f"**{share:.0f} %** of it: fixing them first returns the most money per van hour."
    )
    table = top[list(LOSS_HEADERS)].rename(columns=LOSS_HEADERS)
    table = table.style.format(
        {
            LOSS_HEADERS["lost_fares"]: "{:,.0f}",
            LOSS_HEADERS["empty_hours"]: "{:.1f}",
            LOSS_HEADERS["full_hours"]: "{:.1f}",
            LOSS_HEADERS["pickups_per_hour"]: "{:.1f}",
        }
    )
    return summary, table


def refresh_plan(area: str) -> tuple:
    """Recomputes the "Plan ahead" tab for an area.

    Returns:
        Tomorrow's chart, the rain effect chart, the loss summary and table.
    """
    return (tomorrow_chart(), rain_effect_chart(), *loss_table(area))


# --------------------------------------------------------------- Riding safely

# Colour, symbol and word of each safety level; the level never depends on
# colour alone. "info" only carries tips, so it looks like "good".
LEVEL_STYLE = {
    safety.GOOD: {"color": "#1f8a4c", "fill": "#e6f5ec", "icon": "✓"},
    safety.INFO: {"color": "#1f8a4c", "fill": "#e6f5ec", "icon": "✓"},
    safety.CAUTION: {"color": "#b86e00", "fill": "#fff3d6", "icon": "!"},
    safety.DANGER: {"color": "#c0392b", "fill": "#fde8e8", "icon": "✕"},
}
HOURS_SHOWN = 8
WEATHER_UNAVAILABLE = "The weather forecast cannot be reached right now. It is retried every 10 minutes."
SAFETY_TIPS = """<div class="mb-card"><div class="mb-card-title">Before every ride</div>
<ul class="mb-plan-list">
<li>Check the brakes, tyres and lights. If something is wrong, dock the bike and take another.</li>
<li>Wear a helmet: it is the law in British Columbia.</li>
<li>Use bike lanes where you can, signal your turns and give pedestrians room.</li>
<li>Never ride with headphones in both ears or a phone in your hand.</li>
</ul></div>"""
SAFETY_NOTE = (
    f"Weather from Open-Meteo, forecast for each of the {len(config.AREA_ANCHORS)} areas and refreshed every 10 minutes. "
    "Every station shows its area's forecast: weather models work on a grid of about 2.5 km, "
    "so nearby stations share one anyway. "
    "Air quality is Open-Meteo's forecast of fine particles (PM2.5), a model rather than a measurement, shown on "
    "BC's AQHI-Plus scale (PM2.5 in µg/m³ divided by 10, rounded up). During wildfire smoke, also check the official "
    "AQHI from Environment Canada. "
    "Hay fever: there is no free pollen count for Vancouver, so the dashboard shows which allergy trees usually flower "
    f"this month and counts them within {allergy.RADIUS_M} m of each station from the City's public tree inventory, "
    "mostly street trees; trees on private land are not in it. "
    f"Trees, bike routes and sights: City of Vancouver open data. {citydata.ATTRIBUTION}"
)
COLOUR_WEATHER, COLOUR_HAY_FEVER = "Riding weather", "Hay fever trees nearby"
LAYER_ROUTES, LAYER_SIGHTS = "Bike routes", "Sights"
# Bike routes in blues, so they do not read as a safety level.
ROUTE_COLORS = {True: "#1f5fa8", False: "#8fb3d9"}
ROUTE_NAMES = {True: "Bike route, all ages", False: "Other bike route"}
# Sights in pink, purple and near-black, clear of the safety and hay fever colours.
SIGHT_COLORS = {citydata.PARK: "#d65fa8", citydata.ART: "#8e44ad", citydata.CULTURE: "#333333"}
# Hay fever bands, from none (grey) to many trees (dark brown).
HAY_COLORS = dict(zip([label for _, label in allergy.BANDS], ["#cfd6dc", "#f3cf7a", "#e0922f", "#9c4f12"]))
HAY_STATIONS_SHOWN = 5


@queries.ttl_cache()
def _fetch_weather() -> pd.DataFrame:
    """Downloads the area forecasts once per cycle (failures are not cached)."""
    return safety.fetch_area_weather()


def area_weather() -> pd.DataFrame:
    """Returns the area forecasts, or an empty frame when Open-Meteo is unreachable."""
    try:
        return _fetch_weather()
    except requests.RequestException:
        logger.exception("weather forecast unavailable")
        return pd.DataFrame()


@queries.ttl_cache()
def _fetch_air() -> pd.DataFrame:
    """Downloads the area air-quality forecasts once per cycle (failures are not cached)."""
    return safety.fetch_area_air()


def area_air() -> pd.DataFrame:
    """Returns the area PM2.5 forecasts, or an empty frame when they are unavailable.

    The weather warnings do not depend on it: without air quality they are
    shown as before, with no air column values.
    """
    try:
        return _fetch_air()
    except (requests.RequestException, KeyError, ValueError):
        logger.exception("air-quality forecast unavailable")
        return pd.DataFrame()


def _level_word(level: str) -> str:
    """Renders a safety level as a coloured pill with its symbol and word."""
    style = LEVEL_STYLE[level]
    return (
        f'<span class="sf-pill" style="color:{style["color"]};background:{style["fill"]}">'
        f'{style["icon"]} {safety.LEVEL_WORDS[level]}</span>'
    )


def safety_banner(outlook: pd.DataFrame) -> str:
    """Builds the one-line verdict for the next hour across the network.

    Args:
        outlook: Output of safety.area_outlook.

    Returns:
        An HTML banner coloured by the worst level.
    """
    if outlook.empty:
        return f'<div class="sf-banner" style="--level:{MUTED}">{WEATHER_UNAVAILABLE}</div>'
    level, sentence = safety.headline(outlook)
    style = LEVEL_STYLE[level]
    until = _local(utcnow()) + pd.Timedelta(hours=1)
    return (
        f'<div class="sf-banner" style="--level:{style["color"]};background:{style["fill"]}">'
        f'<div class="sf-banner-word" style="color:{style["color"]}">{style["icon"]} {safety.LEVEL_WORDS[level]}</div>'
        f'<div class="sf-banner-text">{html.escape(sentence)}</div>'
        f'<div class="sf-banner-sub">Next hour, until about {until:%H:%M}</div></div>'
    )


def _air_cell(pm25: float) -> str:
    """Shows an AQHI-Plus value with its risk word, or a dash when unknown."""
    index = safety.aqhi_plus(pm25)
    if index is None:
        return '<span class="mb-muted">–</span>'
    return f'{index} <span class="mb-muted">{safety.air_words(index).removesuffix(" risk")}</span>'


def area_cards(outlook: pd.DataFrame, area: str) -> str:
    """Builds a compact table of the areas and one list of what to watch for.

    Areas usually share their weather, so each warning is written once, with
    the areas it applies to when not all of them, instead of once per area.

    Args:
        outlook: Output of safety.area_outlook.
        area: An area name, or ALL_AREAS.

    Returns:
        HTML with the area table (worst level first) and the warnings.
    """
    outlook = filter_area(outlook, area)
    if outlook.empty:
        return ""
    order = outlook["level"].map(safety.LEVELS.index)
    outlook = outlook.assign(order=order).sort_values(["order", "area"], ascending=[False, True])
    rows = "".join(
        f'<tr><td class="sf-area">{html.escape(row.area)}</td>'
        f'<td>{row.sky} · {row.temperature:.0f} °C <span class="mb-muted">(feels {row.feels_like:.0f})</span></td>'
        f'<td class="sf-num">{row.precipitation:.1f} mm</td><td class="sf-num">{row.gusts:.0f} km/h</td>'
        f'<td class="sf-num">{_air_cell(row.pm2_5)}</td><td>{_level_word(row.level)}</td></tr>'
        for row in outlook.itertuples()
    )
    table = (
        '<div class="mb-card"><div class="mb-card-title">Each area, next hour</div>'
        '<table class="sf-table"><thead><tr><th>Area</th><th>Weather</th><th class="sf-num">Rain</th>'
        f'<th class="sf-num">Gusts</th><th class="sf-num">Air</th><th>Verdict</th></tr></thead>'
        f'<tbody>{rows}</tbody></table></div>'
    )
    # Each warning once, worst first, with the areas it applies to.
    warnings: dict[str, tuple] = {}
    for row in outlook.itertuples():
        for alert in row.alerts:
            _, places = warnings.setdefault(alert.title, (alert, []))
            places.append(row.area)
    everywhere = len(outlook)
    items = "".join(
        f'<li><b>{alert.icon} {html.escape(alert.title)}.</b> {html.escape(alert.advice)}'
        + ("" if len(places) == everywhere else f' <span class="mb-muted">({html.escape(", ".join(places))})</span>')
        + "</li>"
        for alert, places in sorted(warnings.values(), key=lambda w: -safety.LEVELS.index(w[0].level))
    )
    watch = (
        f'<div class="mb-card"><div class="mb-card-title">What to watch for</div><ul class="sf-alerts">{items}</ul></div>'
        if items else ""
    )
    return f'<div class="sf-stack">{table}{watch}</div>'


def hours_strip(weather: pd.DataFrame, area: str) -> str:
    """Rates the coming hours, so riders can pick a safer time.

    Args:
        weather: Output of safety.parse_forecast.
        area: An area name, or ALL_AREAS for the worst of all areas.

    Returns:
        An HTML card with one tile per hour.
    """
    hours = safety.hourly_outlook(weather, utcnow(), None if area == ALL_AREAS else area)
    where = "worst of all areas" if area == ALL_AREAS else area
    title = f'<div class="mb-card-title">The next hours ({html.escape(where)})</div>'
    if hours.empty:
        return f'<div class="mb-card">{title}<p class="mb-muted">{WEATHER_UNAVAILABLE}</p></div>'
    tiles = []
    for row in hours.head(HOURS_SHOWN).itertuples():
        style = LEVEL_STYLE[row.level]
        start = _local(row.time) - pd.Timedelta(hours=1)
        icon = row.sky.split(" ")[0]
        tiles.append(
            f'<div class="sf-hour" style="border-top-color:{style["color"]}">'
            f'<div class="sf-hour-time">{start:%H:%M}</div><div class="sf-hour-icon">{icon}</div>'
            f'<div class="sf-hour-temp">{row.temperature:.0f} °C</div>'
            f'<div class="sf-hour-detail">💧 {row.precipitation:.1f} mm<br>💨 {row.gusts:.0f} km/h'
            f'{_air_line(row.pm2_5)}{"<br>🔦 dark" if row.dark else ""}</div>'
            f'<div class="sf-hour-level" style="color:{style["color"]}">{style["icon"]} '
            f'{safety.LEVEL_WORDS[row.level]}</div></div>'
        )
    return f'<div class="mb-card">{title}<div class="sf-hours">{"".join(tiles)}</div></div>'


def _air_line(pm25: float) -> str:
    """Adds an hour's AQHI-Plus to its tile, or nothing when unknown."""
    index = safety.aqhi_plus(pm25)
    return "" if index is None else f"<br>🫁 air {index}"


def _bounds(stations: pd.DataFrame, margin: float = 0.01) -> tuple[float, float, float, float]:
    """Returns (lat0, lat1, lon0, lon1) around some stations, with a margin in degrees (about 1 km)."""
    return (
        stations["lat"].min() - margin, stations["lat"].max() + margin,
        stations["lon"].min() - margin, stations["lon"].max() + margin,
    )


def route_traces(bounds: tuple[float, float, float, float]) -> list[go.Scattermap]:
    """Draws the bike routes that reach into the map, all-ages routes on top.

    Each kind of route is one line trace with gaps between its segments, so the
    whole network costs two traces.

    Args:
        bounds: Output of _bounds.

    Returns:
        Up to two line traces; none when the routes file is missing.
    """
    lat0, lat1, lon0, lon1 = bounds
    traces = []
    for aaa in (False, True):
        lons, lats = [], []
        for segment in citydata.bikeways():
            line = segment["line"]
            if segment["aaa"] != aaa or not any(lat0 <= lat <= lat1 and lon0 <= lon <= lon1 for lon, lat in line):
                continue
            lons += [lon for lon, _ in line] + [None]
            lats += [lat for _, lat in line] + [None]
        if lons:
            traces.append(go.Scattermap(
                lon=lons, lat=lats, mode="lines", name=ROUTE_NAMES[aaa], hoverinfo="skip",
                line={"color": ROUTE_COLORS[aaa], "width": 3 if aaa else 2},
            ))
    return traces


def sight_traces(bounds: tuple[float, float, float, float]) -> list[go.Scattermap]:
    """Marks the parks, public art and museums, galleries and theatres in the map.

    Args:
        bounds: Output of _bounds.

    Returns:
        One marker trace per kind of sight that has any in the map.
    """
    lat0, lat1, lon0, lon1 = bounds
    sights = citydata.sights()
    sights = sights[sights["lat"].between(lat0, lat1) & sights["lon"].between(lon0, lon1)]
    traces = []
    for kind in citydata.SIGHT_KINDS:
        rows = sights[sights["kind"] == kind]
        if not rows.empty:
            traces.append(go.Scattermap(
                lat=rows["lat"], lon=rows["lon"], mode="markers", name=kind,
                marker={"size": 7, "color": SIGHT_COLORS[kind], "opacity": 0.8},
                text=rows["name"], customdata=rows["detail"],
                hovertemplate="<b>%{text}</b><br>%{customdata}<extra></extra>",
            ))
    return traces


def hay_fever_counts(stations: pd.DataFrame, month: int) -> tuple[pd.DataFrame, list[str], bool]:
    """Counts the allergy trees near each station for the hay fever card and map.

    Args:
        stations: Stations with station_id, lat and lon (queries.overview()).
        month: The current month, 1 to 12.

    Returns:
        A tuple (stations with one count column per genus, total and trees,
        a phrase such as "12 oak, 3 birch"; the genera counted; whether they
        are in flower now). Out of season every allergy genus is counted.
    """
    genera, in_season = allergy.map_genera(month)
    if stations.empty:
        return stations, genera, in_season
    hay = stations.merge(allergy.trees_near(stations, citydata.allergy_trees(), genera), on="station_id")
    hay["trees"] = [
        ", ".join(
            f"{count} {allergy.POLLEN_TREES[genus][0]}"
            for count, genus in sorted(((int(row[genus]), genus) for genus in genera), reverse=True) if count
        ) or "none"
        for _, row in hay.iterrows()
    ]
    return hay, genera, in_season


def hay_fever_card(hay: pd.DataFrame, genera: list[str], in_season: bool, month: int, area: str) -> str:
    """Says which allergy trees are in flower and where most of them grow.

    Args:
        hay: Output of hay_fever_counts, filtered to the area; may be empty.
        genera: The genera counted.
        in_season: Whether they are in flower now.
        month: The current month, 1 to 12.
        area: An area name, or ALL_AREAS.

    Returns:
        An HTML card.
    """
    radius = allergy.RADIUS_M
    if in_season:
        lead = f"<b>Usually in flower now:</b> {allergy.names(genera)}."
        ranking = f"Most of these trees within {radius} m"
    else:
        upcoming = ", then ".join(
            f"{allergy.names(starting)} in {calendar.month_name[start]}" for start, starting in allergy.coming_up(month)
        )
        lead = f"<b>No allergy trees flower in {calendar.month_name[month]}.</b> Next: {upcoming}."
        ranking = f"Most allergy trees within {radius} m, for when they flower"
    body = ""
    if not hay.empty:
        top = hay[hay["total"] > 0].sort_values(["total", "name"], ascending=[False, True]).head(HAY_STATIONS_SHOWN)
        items = "".join(
            f'<li><b>{html.escape(row.name)}</b>: {row.total} tree{"" if row.total == 1 else "s"} '
            f'<span class="mb-muted">({html.escape(row.trees)})</span></li>'
            for row in top.itertuples()
        )
        none = int((hay["total"] == 0).sum())
        where = "the network" if area == ALL_AREAS else html.escape(area)
        body = (
            (f'<div class="sf-sub">{ranking}</div><ul class="sf-alerts">{items}</ul>' if items else "")
            + f'<p class="mb-muted">{none} of {len(hay)} stations in {where} have none within {radius} m.</p>'
        )
    return (
        f'<div class="mb-card"><div class="mb-card-title">🌳 Hay fever</div><p class="sf-lead">{lead}</p>{body}'
        f'<p class="mb-note">Usual flowering months for the Lower Mainland, not a pollen count. Colour the map by '
        f'"{COLOUR_HAY_FEVER}" to see every station.</p></div>'
    )


def safety_map(
    stations: pd.DataFrame, outlook: pd.DataFrame, hay: pd.DataFrame, area: str,
    colour_by: str, layers: list[str], in_season: bool,
) -> go.Figure | None:
    """Maps the stations, coloured by their area's safety level or by allergy trees nearby.

    Args:
        stations: Output of queries.overview(), filtered to the area.
        outlook: Output of safety.area_outlook; may be empty.
        hay: Output of hay_fever_counts for the same stations.
        area: An area name, or ALL_AREAS.
        colour_by: COLOUR_WEATHER or COLOUR_HAY_FEVER.
        layers: Any of LAYER_ROUTES and LAYER_SIGHTS, drawn under the stations.
        in_season: Whether the trees counted in hay are in flower now.

    Returns:
        A Plotly map, or None without the data its colours need.
    """
    if stations.empty:
        return None
    radius = allergy.RADIUS_M
    if colour_by == COLOUR_HAY_FEVER:
        if hay.empty:
            return None
        frame = hay.assign(band=hay["total"].map(allergy.band))
        legend_title = f"Trees in flower within {radius} m:" if in_season else f"Allergy trees within {radius} m:"
        points = px.scatter_map(
            frame, lat="lat", lon="lon", color="band", color_discrete_map=HAY_COLORS,
            category_orders={"band": list(HAY_COLORS)}, hover_name="name",
            hover_data={"trees": True, "num_bikes": True, "band": False, "lat": False, "lon": False},
            labels={"trees": f"Within {radius} m", "num_bikes": "Bikes to rent"},
        )
    else:
        if outlook.empty:
            return None
        frame = stations.merge(outlook[["area", "level", "sky", "temperature", "precipitation", "gusts", "pm2_5"]], on="area")
        frame["safety"] = frame["level"].map(safety.LEVEL_WORDS)
        frame["air"] = [str(safety.aqhi_plus(pm25) or "–") for pm25 in frame["pm2_5"]]
        colors = {safety.LEVEL_WORDS[level]: style["color"] for level, style in LEVEL_STYLE.items()}
        legend_title = ""
        points = px.scatter_map(
            frame, lat="lat", lon="lon", color="safety", color_discrete_map=colors,
            category_orders={"safety": list(dict.fromkeys(safety.LEVEL_WORDS.values()))},
            hover_name="name",
            hover_data={
                "sky": True, "temperature": ":.0f", "precipitation": ":.1f", "gusts": ":.0f", "air": True,
                "num_bikes": True, "num_docks": True, "safety": False, "lat": False, "lon": False, "pm2_5": False,
            },
            labels={
                "sky": "Next hour", "temperature": "°C", "precipitation": "Rain (mm)", "gusts": "Gusts (km/h)",
                "air": "Air (AQHI-Plus)", "num_bikes": "Bikes to rent", "num_docks": "Free docks",
            },
        )
    # Stations first in the legend, before the routes and sights.
    points.update_traces(marker={"size": 12, "opacity": 0.9}, legendrank=1)
    bounds = _bounds(frame)
    under = (route_traces(bounds) if LAYER_ROUTES in layers else []) + (
        sight_traces(bounds) if LAYER_SIGHTS in layers else []
    )
    figure = go.Figure(data=[*under, *points.data], layout=points.layout)
    figure.update_layout(
        height=460, margin={"l": 0, "r": 0, "t": 0, "b": 0},
        map={"style": "carto-positron", **map_view(frame, area, width=540, height=460)},
        legend={
            "orientation": "h", "y": 0.01, "x": 0.01, "bgcolor": "rgba(255,255,255,0.85)",
            "title": {"text": legend_title, "side": "top"},
        },
        font={"family": "Inter, system-ui, sans-serif", "color": INK, "size": 14},
    )
    return figure


def refresh_safety(area: str, colour_by: str = COLOUR_WEATHER, layers: list[str] | None = None) -> tuple:
    """Recomputes the Riding safely tab.

    Args:
        area: An area name, or ALL_AREAS.
        colour_by: COLOUR_WEATHER or COLOUR_HAY_FEVER, for the map.
        layers: Any of LAYER_ROUTES and LAYER_SIGHTS, for the map.

    Returns:
        The banner, the area cards, the hourly strip, the map and the hay
        fever card.
    """
    weather = safety.add_air(area_weather(), area_air())
    outlook = safety.area_outlook(weather, utcnow()) if not weather.empty else pd.DataFrame()
    try:
        stations = filter_area(queries.overview(), area)
    except SQLAlchemyError:
        logger.exception("station data unavailable")
        stations = pd.DataFrame()
    month = _local(utcnow()).month
    hay, genera, in_season = hay_fever_counts(stations, month)
    return (
        safety_banner(outlook),
        area_cards(outlook, area),
        hours_strip(weather, area),
        safety_map(stations, outlook, hay, area, colour_by, layers or [], in_season),
        hay_fever_card(hay, genera, in_season, month, area),
    )


# ------------------------------------------------------------------ Plan a ride

RIDE_INTRO = (
    '<div class="mb-intro mb-intro-ride"><b>For riders.</b> Pick two stations to compare ways to ride between '
    "them: the calmest, the most direct, past the fewest allergy trees in flower, and the most scenic. "
    "The area filter at the top does not apply here.</div>"
)
RIDE_COLORS = {
    routes.CALM: "#1f5fa8", routes.DIRECT: "#6b7280", routes.LOW_POLLEN: "#2e8b57", routes.SCENIC: "#d65fa8",
}
RIDE_DEFAULTS = ("Science World", "Stanley Park - Vancouver Aquarium")
RIDE_NOTE = (
    f"Routes are planned on the City of Vancouver's streets, roads it does not run (such as Stanley Park Drive and "
    f"the bridges) and its bike routes, including the Seawall. Busy streets are arterials and collectors without a "
    f"bike route: there is no free live traffic feed for Vancouver, so the type of street stands in for traffic. "
    f"Times assume an easy {routes.SPEED_KMH:.0f} km/h and do not count hills or traffic lights. One-way streets "
    f"are known but not their direction, so calm routes avoid them; follow the signs. Trees in flower are counted "
    f"within {routes.TREE_REACH_M:.0f} m of the route from the City's tree inventory (mostly street trees), and "
    f"sights within {routes.SIGHT_REACH_M:.0f} m. UBC's campus roads are not in the City's data, so rides to or "
    f"from UBC stations cannot be planned yet. {citydata.ATTRIBUTION}"
)


@cache
def ride_network() -> routes.Network:
    """Builds the routing network once per process (about a second)."""
    return routes.build_network(citydata.streets(), citydata.bikeways(), citydata.allergy_trees(), citydata.sights())


def ride_choices() -> tuple:
    """Fills both station pickers, with a ride along the Seawall chosen to start with."""
    names = sorted(queries.station_list()["name"].unique())
    first, second = (name if name in names else None for name in RIDE_DEFAULTS)
    if first is None or second is None:
        first, second = (names[:2] + [None, None])[:2]
    return gr.update(choices=names, value=first), gr.update(choices=names, value=second)


def _ride_message(text: str) -> str:
    """A card with one sentence, for when no ride can be shown."""
    return f'<div class="mb-card"><p class="sf-lead">{html.escape(text)}</p></div>'


def _next_hour(outlook: pd.DataFrame, areas: list[str]) -> str:
    """Says what the next hour looks like at both ends of a ride."""
    if outlook.empty:
        return ""
    parts = []
    for area in dict.fromkeys(areas):
        rows = outlook[outlook["area"] == area]
        if not rows.empty:
            row = rows.iloc[0]
            parts.append(
                f"<li>{html.escape(area)}: {_level_word(row.level)} {row.sky} · air {_air_cell(row.pm2_5)}</li>"
            )
    return f'<div class="sf-sub">Next hour</div><ul class="sf-alerts">{"".join(parts)}</ul>' if parts else ""


def ride_card(
    network: routes.Network, found: list[routes.Route], start: str, end: str,
    in_flower: list[str], month: int, outlook_line: str,
) -> str:
    """Compares the planned routes in a table.

    Args:
        network: Output of ride_network.
        found: Output of routes.plan, at least one route.
        start: Name of the first station.
        end: Name of the second station.
        in_flower: Genera in flower now.
        month: The current month, 1 to 12.
        outlook_line: Output of _next_hour.

    Returns:
        An HTML card.
    """
    rows = []
    for route in found:
        names = " and ".join(route.profiles)
        why = routes.PROFILE_WHY[route.profiles[0]]
        via = ", ".join(html.escape(name) for name in routes.via(network, route))
        warning = (
            f'<div class="rd-warn">⚠️ {route.one_way:,.0f} m on one-way streets: check the direction, '
            f"or walk the bike.</div>" if route.one_way >= 50 else ""
        )
        bike = route.share(routes.ALL_AGES) + route.share(routes.BIKE_ROUTE)
        trees = sum(route.trees.values())
        tree_cell = "–" if not in_flower else f"{trees}" + (
            f'<div class="rd-small">{allergy.names(sorted(route.trees, key=route.trees.get, reverse=True)[:2])}</div>'
            if trees else ""
        )
        rows.append(
            f'<tr><td class="rd-route"><span class="rd-swatch" style="background:{RIDE_COLORS[route.profiles[0]]}">'
            f"</span><b>{names}</b><div class=\"rd-small\">{why[0].upper() + why[1:]}."
            f'{f" Via {via}." if via else ""}</div>{warning}</td>'
            f'<td class="sf-num">{route.length / 1000:.1f} km<div class="rd-small">{route.minutes:.0f} min</div></td>'
            f'<td class="sf-num">{bike:.0%}<div class="rd-small">{route.share(routes.ALL_AGES):.0%} all ages</div></td>'
            f'<td class="sf-num">{route.share(routes.BUSY):.0%}</td><td class="sf-num">{tree_cell}</td>'
            f'<td class="sf-num">{len(route.sights)}</td></tr>'
        )
    if in_flower:
        trees_note = f"Usually in flower now: {allergy.names(in_flower)}."
    else:
        trees_note = (
            f"No allergy trees flower in {calendar.month_name[month]}, so there is no route around them; "
            f"it returns when the first trees flower."
        )
    return (
        f'<div class="mb-card"><div class="mb-card-title">{html.escape(start)} → {html.escape(end)}</div>'
        f"{outlook_line}"
        '<table class="sf-table rd-table"><thead><tr><th>Route</th><th class="sf-num">Length</th>'
        '<th class="sf-num">On bike routes</th><th class="sf-num">On busy streets</th>'
        '<th class="sf-num">Trees in flower</th><th class="sf-num">Sights</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>'
        f'<p class="mb-note">{trees_note} Trees in flower within {routes.TREE_REACH_M:.0f} m of the route and '
        f"sights within {routes.SIGHT_REACH_M:.0f} m. When two ways of choosing agree, they share one row.</p></div>"
    )


def ride_map(network: routes.Network, found: list[routes.Route], ends: pd.DataFrame) -> go.Figure:
    """Draws the planned routes, the sights near them and the two stations.

    Args:
        network: Output of ride_network.
        found: Output of routes.plan, at least one route; the first is drawn on top.
        ends: The two stations, with name, lat and lon.

    Returns:
        A Plotly map.
    """
    traces = []
    near = sorted({sight for route in found for sight in route.sights})
    sights = network.sights.iloc[near]
    for kind in citydata.SIGHT_KINDS:
        rows = sights[sights["kind"] == kind]
        if not rows.empty:
            traces.append(go.Scattermap(
                lat=rows["lat"], lon=rows["lon"], mode="markers", name=kind,
                marker={"size": 7, "color": SIGHT_COLORS[kind], "opacity": 0.7},
                text=rows["name"], customdata=rows["detail"],
                hovertemplate="<b>%{text}</b><br>%{customdata}<extra></extra>",
            ))
    for order, route in reversed(list(enumerate(found))):
        name = " and ".join(route.profiles)
        traces.append(go.Scattermap(
            lon=[lon for lon, _ in route.line], lat=[lat for _, lat in route.line], mode="lines", name=name,
            line={"color": RIDE_COLORS[route.profiles[0]], "width": 6 if order == 0 else 4},
            hovertemplate=f"<b>{html.escape(name)}</b><br>{route.length / 1000:.1f} km, {route.minutes:.0f} min<extra></extra>",
            legendrank=order,
        ))
    traces.append(go.Scattermap(
        lat=ends["lat"], lon=ends["lon"], mode="markers", name="Stations", showlegend=False,
        marker={"size": 16, "color": INK}, text=ends["name"], hovertemplate="<b>%{text}</b><extra></extra>",
    ))
    points = pd.DataFrame(
        [(lat, lon) for route in found for lon, lat in route.line], columns=["lat", "lon"]
    )
    figure = go.Figure(data=traces)
    figure.update_layout(
        height=520, margin={"l": 0, "r": 0, "t": 0, "b": 0},
        # The map column is about 480 px wide, and the legend takes some of the height.
        map={"style": "carto-positron", **map_view(points, ALL_AREAS, width=440, height=440)},
        legend={"orientation": "h", "y": 0.01, "x": 0.01, "bgcolor": "rgba(255,255,255,0.85)", "title_text": ""},
        font={"family": "Inter, system-ui, sans-serif", "color": INK, "size": 14},
    )
    return figure


def plan_ride(start: str | None, end: str | None) -> tuple:
    """Plans and compares the rides between two stations.

    Args:
        start: Name of the first station.
        end: Name of the second station.

    Returns:
        The comparison card and the map (None when no ride can be shown).
    """
    if not start or not end:
        return _ride_message("Choose two stations."), None
    if start == end:
        return _ride_message("Choose two different stations."), None
    stations = queries.station_list().drop_duplicates("name").set_index("name")
    if start not in stations.index or end not in stations.index:
        return _ride_message("One of these stations is no longer in the station list."), None
    network = ride_network()
    month = _local(utcnow()).month
    in_flower = allergy.in_flower(month)
    points = {name: (stations.at[name, "lon"], stations.at[name, "lat"]) for name in (start, end)}
    found = routes.plan(network, points[start], points[end], in_flower)
    if not found:
        cut_off = [name for name in (start, end) if network.reach(*points[name]) is None]
        if cut_off:
            return _ride_message(
                f"{' and '.join(cut_off)} {'is' if len(cut_off) == 1 else 'are'} more than "
                f"{routes.STATION_REACH_M:.0f} m from the City's streets, so this ride cannot be planned yet. "
                "UBC's campus roads are not in the City's data."
            ), None
        return _ride_message("No route was found between these stations."), None
    weather = safety.add_air(area_weather(), area_air())
    outlook = safety.area_outlook(weather, utcnow()) if not weather.empty else pd.DataFrame()
    outlook_line = _next_hour(outlook, [stations.at[start, "area"], stations.at[end, "area"]])
    ends = stations.loc[[start, end], ["lat", "lon"]].reset_index()
    return (
        ride_card(network, found, start, end, in_flower, month, outlook_line),
        ride_map(network, found, ends),
    )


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
    figure.for_each_trace(lambda trace: trace.update(name=trace.name.capitalize()))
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
    figure.for_each_trace(lambda trace: trace.update(name=trace.name.capitalize()))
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
    table = table[list(TRUST_HEADERS)].rename(columns=TRUST_HEADERS)
    errors = [TRUST_HEADERS[c] for c in ("baseline_error", "model_error", "difference")]
    return summary, _two_decimals(table, errors)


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


# ---------------------------------------------------------------------- Station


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
    info = queries.station_list()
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


# ------------------------------------------------------------- Demand patterns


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
        due = forecast.RETRAIN_EVERY.total_seconds() / 60
        state = "bad" if run_age > due + 120 else ("ok" if gain >= -2 else "warn")
        cards.append(
            _card(
                "Model error vs baseline", f"{gain:+.1f}%",
                f"Held-out error {status['last_model_mae']:.2f} vs {status['last_baseline_mae']:.2f} "
                f"bikes (negative = worse); trained {run_age / 60:.0f} h ago, retrained daily",
                state,
            )
        )
    overdue = int(status["overdue_forecasts"])
    cards.append(
        _card("Forecasts awaiting a score", f"{overdue}",
              "Due over 15 min ago with a snapshot to score them", _state(overdue, 0, 261, higher_is_better=False))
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
    labels = ["Today" if d == today else f"{pd.Timestamp(d):%a %d}" for d in daily["day"]]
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
    figure.update_layout(yaxis={"range": [0, 115], "title": "Collected", "ticksuffix": "%"})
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


def refresh_accuracy(area: str, period: str, start: str | None, end: str | None) -> tuple:
    """Recomputes the forecast accuracy panels for the chosen area and dates."""
    errors = accuracy.select_errors(queries.forecast_errors(), area, period, start, end)
    return (
        accuracy_headline(errors),
        trend_chart(errors),
        predicted_actual_chart(errors),
        accuracy_chart(errors),
        area_error_chart(errors),
        training_chart(),
        *trust_table(area),
    )


def refresh_all() -> tuple:
    """Recomputes the panels without filters.

    Returns:
        The demand patterns of "Plan ahead" and the health panels of Admin, in
        layout order.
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
    names = sorted(filter_area(queries.station_list(), area)["name"].tolist())
    return gr.update(choices=names, value=current if current in names else (names[0] if names else None))


THEME = gr.themes.Base(
    primary_hue=gr.themes.colors.orange,
    neutral_hue=gr.themes.colors.slate,
    font=[gr.themes.GoogleFont("Inter"), "system-ui", "sans-serif"],
    radius_size=gr.themes.sizes.radius_lg,
    text_size=gr.themes.sizes.text_lg,
).set(
    body_background_fill="#f4f6f8",
    body_text_color=INK,
    block_background_fill="white",
    block_border_width="0px",
    block_shadow="0 1px 3px rgba(16, 24, 40, 0.08)",
    block_label_background_fill="white",
    block_title_text_weight="600",
)

APP_CSS = f"""
.gradio-container {{max-width: 1400px !important; width: 100% !important; margin: auto;}}
.gradio-container p, .gradio-container label, .gradio-container span {{font-family: var(--font);}}
/* Gradio sets table cells in a monospace font; use the page font instead. */
.table-wrap, .table-wrap * {{font-family: var(--font) !important; font-size: 15px;}}
/* Header band: title, data freshness and the area filter. */
.mb-top {{background: linear-gradient(120deg, {INK} 0%, #1f4e79 60%, #2f6f9f 100%) !important;
          border-radius: 20px !important; padding: 18px 22px !important; align-items: center;}}
.mb-top .block {{background: transparent !important; box-shadow: none !important;}}
.mb-top .mb-area {{background: white !important; border-radius: 12px !important;}}
.mb-header {{display: flex; justify-content: space-between; align-items: center;}}
.mb-brand {{display: flex; gap: 16px; align-items: center;}}
.mb-logo {{font-size: 44px;}}
@media (max-width: 640px) {{
  .mb-logo {{display: none;}}
  .mb-title {{font-size: 24px;}}
  .mb-tagline {{font-size: 15px;}}
  button[role="tab"] {{font-size: 15px !important; padding: 8px 10px !important;}}
  .mb-part > .tab-wrapper button[role="tab"], .mb-subtabs button[role="tab"] {{font-size: 14px !important;}}
}}
.mb-title {{font-size: 30px; font-weight: 800; color: white; letter-spacing: -.01em;}}
.mb-tagline {{font-size: 17px; color: #d7e6f3; margin-top: 2px;}}
.mb-sub {{font-size: 15px; color: #b9cfe2; margin-top: 4px;}}
.mb-sub b {{color: white;}}
.mb-badge {{font-size: 13px; font-weight: 700; background: {YELLOW}; color: {INK};
            border-radius: 999px; padding: 3px 12px; vertical-align: middle; margin-left: 8px;}}
.mb-badge-sim {{background: #dfe7ee;}}
/* Tabs: large, so the two parts read as the main choice. */
button[role="tab"] {{font-size: 18px !important; font-weight: 700 !important; padding: 10px 18px !important;}}
.mb-part > .tab-wrapper button[role="tab"], .mb-subtabs button[role="tab"] {{font-size: 16px !important;}}
.mb-intro {{font-size: 17px; color: {INK}; background: white; border-radius: 14px; padding: 12px 18px;
            border-left: 6px solid {ORANGE}; box-shadow: 0 1px 3px rgba(16, 24, 40, 0.08);}}
.mb-intro-safety {{border-left-color: #1f8a4c;}}
.mb-intro-ride {{border-left-color: #1f5fa8;}}
.mb-kpis {{display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 16px;}}
.mb-kpi {{background: white; border-radius: 16px; padding: 18px 20px;
          box-shadow: 0 1px 3px rgba(16, 24, 40, 0.08), 0 6px 16px rgba(16, 24, 40, 0.04);}}
.mb-kpi-label {{font-size: 16px; font-weight: 700; color: {MUTED};}}
.mb-kpi-value {{font-size: 46px; font-weight: 800; color: {INK}; line-height: 1.1; margin-top: 4px;}}
.mb-kpi-detail {{font-size: 15px; color: {MUTED};}}
.mb-red .mb-kpi-value {{color: {STATE_COLORS["No bikes"]};}}
.mb-blue .mb-kpi-value {{color: {STATE_COLORS["No free docks"]};}}
.mb-orange .mb-kpi-value {{color: {ORANGE};}}
.mb-card {{background: white; border-radius: 16px; padding: 18px 20px;
           box-shadow: 0 1px 3px rgba(16, 24, 40, 0.08), 0 6px 16px rgba(16, 24, 40, 0.04);}}
.mb-card + .mb-card {{margin-top: 16px;}}
.mb-card-title {{font-size: 18px; font-weight: 800; color: {INK}; margin-bottom: 8px;}}
.mb-trips {{margin: 0; padding-left: 22px;}}
.mb-trips li {{padding: 10px 0; border-bottom: 1px solid #eef1f4;}}
.mb-trips li:last-child {{border-bottom: none;}}
.mb-trip {{font-size: 18px; color: {INK};}}
.mb-trip-to {{font-size: 16px; color: {MUTED}; margin: 2px 0 6px;}}
.mb-chips {{display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px;}}
.mb-chip {{font-size: 13px; font-weight: 600; border-radius: 999px; padding: 2px 10px; display: inline-block;}}
.mb-chip-red {{background: #fde8e8; color: #a12a2a;}}
.mb-chip-blue {{background: #e3edf8; color: #24507f;}}
.mb-plan {{background: #eaf2fa;}}
.mb-plan-head {{font-size: 20px; font-weight: 700; color: {INK}; margin-bottom: 6px;}}
.mb-plan-list {{margin: 0; padding-left: 20px; color: {INK}; font-size: 16px;}}
.mb-plan-list li {{margin: 6px 0;}}
.mb-muted {{color: {MUTED}; font-size: 16px; margin: 6px 0 0;}}
.mb-note {{color: {MUTED}; font-size: 14px; margin: 10px 0 0;}}
.mon-title {{font-size: 15px !important;}}
.mon-detail, .mon-state {{font-size: 14px !important;}}
.sf-banner {{border-left: 8px solid var(--level); border-radius: 14px; padding: 16px 20px; background: white;
             box-shadow: 0 1px 3px rgba(16, 24, 40, 0.08);}}
.sf-banner-word {{font-size: 15px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em;}}
.sf-banner-text {{font-size: 24px; font-weight: 600; color: {INK}; margin: 4px 0;}}
.sf-banner-sub {{font-size: 14px; color: {MUTED};}}
.sf-stack {{display: flex; flex-direction: column; gap: 14px;}}
.sf-table {{width: 100%; border-collapse: collapse; font-size: 15px;}}
.sf-table th {{text-align: left; font-size: 13px; color: {MUTED}; font-weight: 600; padding: 6px 8px; background: none;}}
.gradio-container .sf-table, .gradio-container .sf-table tr, .gradio-container .sf-table th, .gradio-container .sf-table td {{border: none !important;}}
.gradio-container .sf-table td {{padding: 9px 8px; border-bottom: 1px solid #eef1f4 !important; color: {INK}; white-space: nowrap;}}
.sf-table td.sf-area {{white-space: normal;}}
.sf-table tr:last-child td {{border-bottom: none;}}
.sf-table .sf-num {{text-align: right; white-space: nowrap;}}
.sf-table .sf-area {{font-size: 15px;}}
.sf-grid {{display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 14px;}}
.sf-card {{background: white; border-radius: 14px; padding: 14px 16px; border-top: 6px solid var(--level);
           box-shadow: 0 1px 3px rgba(16, 24, 40, 0.08);}}
.sf-card-head {{display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;}}
.sf-area {{font-size: 18px; font-weight: 700; color: {INK};}}
.sf-pill {{font-size: 13px; font-weight: 700; border-radius: 999px; padding: 3px 10px; white-space: nowrap;}}
.sf-sky {{font-size: 16px; color: {INK}; margin-top: 6px;}}
.sf-stats {{font-size: 14px; color: {MUTED}; margin: 2px 0 6px;}}
.sf-alerts {{margin: 0; padding-left: 0; list-style: none; font-size: 16px; color: {INK};}}
.sf-alerts li {{margin: 4px 0;}}
.sf-lead {{font-size: 16px; color: {INK}; margin: 0 0 10px;}}
.sf-sub {{font-size: 15px; font-weight: 700; color: {MUTED}; margin: 6px 0 4px;}}
.sf-hours {{display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 10px;}}
.sf-hour {{border: 1px solid #e6eaee; border-top: 6px solid; border-radius: 12px; padding: 10px; text-align: center;}}
.sf-hour-time {{font-size: 16px; font-weight: 700; color: {INK};}}
.sf-hour-icon {{font-size: 28px; line-height: 1.3;}}
.sf-hour-temp {{font-size: 18px; font-weight: 600; color: {INK};}}
.sf-hour-detail {{font-size: 13px; color: {MUTED}; margin: 4px 0;}}
.sf-hour-level {{font-size: 13px; font-weight: 700;}}
.gradio-container .rd-table td.rd-route {{white-space: normal; min-width: 240px;}}
.rd-table th {{white-space: normal;}}
.rd-table td {{vertical-align: top;}}
.rd-swatch {{display: inline-block; width: 22px; height: 6px; border-radius: 3px; margin-right: 8px;
             vertical-align: middle;}}
.rd-small {{font-size: 13px; color: {MUTED}; white-space: normal;}}
.rd-warn {{font-size: 13px; color: #8a5a00; margin-top: 2px;}}
"""

# Force the light theme: the custom cards are designed for a white page.
LIGHT_MODE = """
<script>
const url = new URL(window.location);
if (url.searchParams.get('__theme') !== 'light') {
  url.searchParams.set('__theme', 'light');
  window.location.replace(url);
}
</script>
"""


def build_app() -> gr.Blocks:
    """Builds the dashboard layout and wires its refresh logic.

    Returns:
        The Gradio app, ready to launch.
    """
    # Station names are loaded with the page, so the app starts even when the
    # database cannot be reached; areas come from the configuration.
    areas = [ALL_AREAS, *sorted(config.AREA_ANCHORS)]
    with gr.Blocks(title="Vancouver bike share") as demo:
        timer = gr.Timer(REFRESH_SECONDS)
        with gr.Row(equal_height=True, elem_classes="mb-top"):
            with gr.Column(scale=4):
                header = gr.HTML()
            with gr.Column(scale=1, min_width=240):
                area = gr.Dropdown(
                    choices=areas, value=ALL_AREAS, label="Area of the city", container=True, elem_classes="mb-area"
                )

        with gr.Tab("🚲 Bike inventory · for Mobi staff", elem_classes="mb-part") as bikes_tab:
            gr.HTML(BIKES_INTRO)
            with gr.Tabs(elem_classes="mb-subtabs"):
                with gr.Tab("Right now") as today_tab:
                    cards = gr.HTML()
                    with gr.Row():
                        with gr.Column(scale=3):
                            show = gr.Radio(choices=MAP_FILTERS, value=ALL_STATIONS, show_label=False, container=False)
                            map_plot = gr.Plot(show_label=False)
                            tomorrow = gr.HTML()
                        with gr.Column(scale=2):
                            next_trips = gr.HTML()
                    with gr.Accordion("Full list of bike moves, and settings", open=False):
                        with gr.Row():
                            risk = gr.Dropdown(
                                choices=[(ALL_RISKS, ALL_RISKS), *[(w, r) for r, w in RISK_WORDS.items()]],
                                value=ALL_RISKS, label="Show",
                            )
                            van_capacity = gr.Slider(
                                5, 40, value=actions.VAN_CAPACITY, step=1, label="Bikes one van carries"
                            )
                            trips_available = gr.Slider(
                                1, MAX_TRIPS, value=DEFAULT_TRIPS, step=1, label="Van loads the crews can do this hour"
                            )
                        actions_summary = gr.Markdown()
                        moves_table = gr.Dataframe(
                            label="Bike moves, most urgent first", interactive=False, wrap=True,
                            column_widths=["8%", "22%", "7%", "35%", "11%", "17%"],
                        )
                        risk_table = gr.Dataframe(
                            label="Stations expected to run out in the next hour, and what to do",
                            interactive=False, wrap=True,
                            column_widths=["16%", "13%", "7%", "9%", "8%", "9%", "12%", "26%"],
                        )

                with gr.Tab("Plan ahead") as plan_tab:
                    with gr.Row():
                        tomorrow_plot = gr.Plot(label="Tomorrow: rain and expected riding")
                        rain_plot = gr.Plot(label="How rain changes riding, last 14 days")
                    loss_summary = gr.Markdown()
                    loss_frame = gr.Dataframe(label="Where money is lost, last 7 days", interactive=False, wrap=True)
                    gr.Markdown(LOSS_NOTE)
                    with gr.Accordion("Weekday patterns: where bikes leave and arrive", open=False) as flows_panel:
                        gr.Markdown(FLOW_NOTE)
                        with gr.Row():
                            morning_plot = gr.Plot(label="Morning, 7:00 to 10:00")
                            evening_plot = gr.Plot(label="Evening, 16:00 to 19:00")
                        flow_plot = gr.Plot(label="Net bikes gained per area and weekday hour")
                        heatmap_plot = gr.Plot(label="How full stations are, by area and hour, last 7 days")
                        activity_plot = gr.Plot(label="Riding by hour: dry against rainy hours, last 7 days")

                with gr.Tab("One station") as explorer_tab:
                    gr.Markdown(
                        "**Can I trust the forecast at this station?** Dots on the line mean the forecast was right."
                    )
                    with gr.Row():
                        picker = gr.Dropdown(choices=[], label="Station")
                        window = gr.Dropdown(choices=list(HISTORY_WINDOWS), value="Last 24 hours", label="Period")
                        shown = gr.CheckboxGroup(
                            choices=list(FORECAST_LABELS.values()), value=[FORECAST_LABELS["corrected"]],
                            label="Forecasts",
                        )
                    station_note = gr.Markdown()
                    station_plot = gr.Plot(label="Bikes and forecasts")

        with gr.Tab("🦺 Riding safely · for riders", elem_classes="mb-part") as safety_tab:
            gr.HTML(SAFETY_INTRO.replace('class="mb-intro"', 'class="mb-intro mb-intro-safety"'))
            safety_banner_html = gr.HTML()
            with gr.Row():
                with gr.Column(scale=3):
                    safety_cards = gr.HTML()
                    hay_card = gr.HTML()
                with gr.Column(scale=2):
                    with gr.Row():
                        colour_by = gr.Radio(
                            [COLOUR_WEATHER, COLOUR_HAY_FEVER], value=COLOUR_WEATHER, label="Colour stations by"
                        )
                        layers = gr.CheckboxGroup(
                            [LAYER_ROUTES, LAYER_SIGHTS], value=[LAYER_ROUTES], label="Also show"
                        )
                    safety_map_plot = gr.Plot(show_label=False)
                    gr.HTML(SAFETY_TIPS)
            safety_hours = gr.HTML()
            gr.HTML(f'<p class="mb-note">{SAFETY_NOTE}</p>')

        with gr.Tab("🗺️ Plan a ride · for riders", elem_classes="mb-part") as ride_tab:
            gr.HTML(RIDE_INTRO)
            with gr.Row(equal_height=True):
                ride_from = gr.Dropdown(choices=[], label="From station")
                ride_to = gr.Dropdown(choices=[], label="To station")
                ride_swap = gr.Button("⇄ Swap", scale=0, min_width=110)
            with gr.Row():
                with gr.Column(scale=3):
                    ride_html = gr.HTML()
                with gr.Column(scale=2):
                    ride_plot = gr.Plot(show_label=False)
            gr.HTML(f'<p class="mb-note">{RIDE_NOTE}</p>')

        with gr.Tab("⚙️ Admin") as admin_tab:
            gr.Markdown(
                "**Is the pipeline healthy?** Green tiles need no action; amber and red "
                "ones say what to check. Times are Vancouver time."
            )
            status_board = gr.HTML()
            with gr.Row():
                completeness_plot = gr.Plot(label="Data collected per day (100% = a snapshot every 10 minutes)")
                stations_plot = gr.Plot(label="Stations reporting per snapshot, last 48 h")
            with gr.Accordion("Forecast accuracy", open=False) as accuracy_panel:
                gr.Markdown(CORRECTION_NOTE)
                with gr.Row():
                    period = gr.Dropdown(choices=[*PERIODS, CUSTOM_PERIOD], value=DEFAULT_PERIOD, label="Period")
                    start = gr.DateTime(label="From", include_time=False, type="string", visible=False)
                    end = gr.DateTime(label="To (included)", include_time=False, type="string", visible=False)
                acc_headline = gr.Markdown()
                trend_plot = gr.Plot(label="Is it improving? Error versus the baseline over the previous 24 h")
                predicted_plot = gr.Plot(label="Predicted versus actual bikes")
                with gr.Row():
                    acc_plot = gr.Plot(label="Error per hour")
                    area_plot = gr.Plot(label="Error by area")
                training_plot = gr.Plot(
                    label="Every training run: model error on unseen data versus the baseline (all areas)"
                )
                trust_summary = gr.Markdown()
                trust_frame = gr.Dataframe(label="Forecast used at each station now", interactive=False)

        # Each group: tabs, function, inputs, outputs. A group is recomputed on
        # load, every minute, and when one of its inputs changes.
        groups = [
            ([], refresh_header, [], [header]),
            (
                [bikes_tab, today_tab], refresh_today, [area, show, risk, van_capacity, trips_available],
                [cards, map_plot, next_trips, tomorrow, actions_summary, moves_table, risk_table],
            ),
            (
                [safety_tab], refresh_safety, [area, colour_by, layers],
                [safety_banner_html, safety_cards, safety_hours, safety_map_plot, hay_card],
            ),
            ([plan_tab], refresh_plan, [area], [tomorrow_plot, rain_plot, loss_summary, loss_frame]),
            ([explorer_tab], station_chart, [picker, window, shown], [station_note, station_plot]),
            (
                [admin_tab], refresh_accuracy, [area, period, start, end],
                [acc_headline, trend_plot, predicted_plot, acc_plot, area_plot, training_plot, trust_summary, trust_frame],
            ),
            ([], refresh_all, [], [heatmap_plot, activity_plot, status_board, completeness_plot, stations_plot]),
            ([], refresh_flows, [], [morning_plot, evening_plot, flow_plot]),
        ]
        for tabs, function, inputs, outputs in groups:
            function = _guarded(function, len(outputs))
            demo.load(function, inputs=inputs, outputs=outputs)
            timer.tick(function, inputs=inputs, outputs=outputs, show_progress="hidden")
            for tab in tabs:
                # A plot redrawn in a hidden tab gets the wrong width.
                tab.select(None, js=RESIZE_PLOTS)
            for control in inputs:
                # Sliders refresh when released, not at every step.
                event = control.release if isinstance(control, gr.Slider) else control.change
                event(function, inputs=inputs, outputs=outputs, show_progress="minimal")
        for panel in (accuracy_panel, flows_panel):
            panel.expand(None, js=RESIZE_PLOTS)
        period.change(
            lambda value: [gr.update(visible=value == CUSTOM_PERIOD)] * 2, inputs=period, outputs=[start, end]
        )
        # The ride planner runs when a station is picked, not every minute.
        demo.load(_guarded(ride_choices, 2), outputs=[ride_from, ride_to])
        plan = _guarded(plan_ride, 2)
        for ride_picker in (ride_from, ride_to):
            ride_picker.change(plan, inputs=[ride_from, ride_to], outputs=[ride_html, ride_plot], show_progress="minimal")
        ride_swap.click(lambda first, second: (second, first), inputs=[ride_from, ride_to], outputs=[ride_from, ride_to])
        ride_tab.select(None, js=RESIZE_PLOTS)
        choose = _guarded(station_choices, 1)
        demo.load(choose, inputs=[area, picker], outputs=picker)
        area.change(choose, inputs=[area, picker], outputs=picker)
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
    build_app().launch(
        server_name="0.0.0.0", server_port=int(os.getenv("PORT", "7860")),
        theme=THEME, css=APP_CSS, head=LIGHT_MODE, footer_links=[],
    )


if __name__ == "__main__":
    main()
