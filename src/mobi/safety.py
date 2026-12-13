"""Turns the weather forecast into riding-safety warnings for each area.

The dashboard's "Riding safely" part answers a rider's question: is it safe to
ride in the next hour, and what should I watch out for? Open-Meteo's hourly
forecast is fetched for each area of config.AREA_ANCHORS and every station
takes its area's weather. Weather models work on a grid of about 2.5 km, so
nearby stations would share a forecast anyway.

The forecast is read straight from Open-Meteo, not from the database, so the
warnings stay up even when the database is unavailable, and they cost none
of Neon's free quota. One request covers every area and is cached for ten
minutes, far inside Open-Meteo's free limit.

Air quality comes from Open-Meteo's air-quality forecast (a model, not a
measurement) for the same areas, in a second request. Its fine particles
(PM2.5) are shown on BC's AQHI-Plus scale, the scale BC uses for wildfire
smoke: the hourly PM2.5 in µg/m³ divided by 10 and rounded up.

Everything except fetch_area_weather and fetch_area_air is pure: it takes
DataFrames and returns DataFrames or text.
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

import pandas as pd

from mobi import config
from mobi.ingest import fetch_json

HOURLY = (
    "temperature_2m,apparent_temperature,precipitation,snowfall,weather_code,"
    "wind_speed_10m,wind_gusts_10m,visibility,is_day"
)
COLUMNS = {
    "temperature_2m": "temperature",
    "apparent_temperature": "feels_like",
    "precipitation": "precipitation",
    "snowfall": "snowfall",
    "weather_code": "code",
    "wind_speed_10m": "wind",
    "wind_gusts_10m": "gusts",
    "visibility": "visibility",
    "is_day": "is_day",
}
FORECAST_HOURS = 12

# Levels, from no concern to "do not ride". The order matters: the worst wins.
GOOD, INFO, CAUTION, DANGER = "good", "info", "caution", "danger"
LEVELS = [GOOD, INFO, CAUTION, DANGER]
LEVEL_WORDS = {
    GOOD: "Good to ride",
    INFO: "Good to ride",
    CAUTION: "Ride with care",
    DANGER: "Avoid riding if you can",
}

# Thresholds. Rain and gusts follow common cycling advice: from about 40 km/h
# gusts push a bike sideways, from about 60 km/h they can push a rider into
# traffic (the planning module also counts 40 km/h as strong wind).
RAIN_MM = 0.2
HEAVY_RAIN_MM = 4.0
HEAVY_SNOW_CM = 1.0
WINDY_GUSTS_KMH = 40
STORM_GUSTS_KMH = 60
ICE_CELSIUS = 1.0
COLD_FEELS_LIKE = -5.0
HOT_CELSIUS = 30.0
FOG_METRES = 1000
# AQHI-Plus bands, as BC words them: 1–3 low, 4–6 moderate, 7–10 high,
# above 10 very high.
AIR_MODERATE, AIR_HIGH, AIR_VERY_HIGH = 4, 7, 11
AIR_WORDS = [(AIR_VERY_HIGH, "very high risk"), (AIR_HIGH, "high risk"), (AIR_MODERATE, "moderate risk"), (1, "low risk")]

# WMO weather codes as Open-Meteo returns them.
THUNDER_CODES = {95, 96, 99}
FREEZING_CODES = {56, 57, 66, 67}
SNOW_CODES = {71, 73, 75, 77, 85, 86}
FOG_CODES = {45, 48}
CODE_WORDS = [
    ({0}, "☀️", "Clear"),
    ({1}, "🌤️", "Mostly clear"),
    ({2}, "⛅", "Partly cloudy"),
    ({3}, "☁️", "Cloudy"),
    (FOG_CODES, "🌫️", "Fog"),
    ({51, 53, 55}, "🌦️", "Drizzle"),
    (FREEZING_CODES, "🧊", "Freezing rain"),
    ({61, 63, 65, 80, 81, 82}, "🌧️", "Rain"),
    (SNOW_CODES, "🌨️", "Snow"),
    (THUNDER_CODES, "⛈️", "Thunderstorm"),
]


@dataclass(frozen=True)
class Alert:
    """One warning for riders."""

    level: str
    icon: str
    title: str
    advice: str


def describe(code: float) -> tuple[str, str]:
    """Words a WMO weather code.

    Returns:
        A tuple (emoji, plain words), e.g. ("🌧️", "Rain").
    """
    for codes, icon, words in CODE_WORDS:
        if code in codes:
            return icon, words
    return "🌡️", "Unknown"


def parse_forecast(payload: list[dict] | dict, areas: list[str]) -> pd.DataFrame:
    """Converts Open-Meteo's answer for several locations into one table.

    Args:
        payload: The JSON answer: a list with one entry per location, in the
            order requested (a single location comes back as one object).
        areas: The area names, in the same order as the locations.

    Returns:
        One row per area and hour: area, time (naive UTC, the end of the
        hour that precipitation, snowfall and gusts describe) and the
        columns of COLUMNS.
    """
    if isinstance(payload, dict):
        payload = [payload]
    frames = []
    for area, location in zip(areas, payload):
        hourly = location["hourly"]
        frame = pd.DataFrame({name: hourly[key] for key, name in COLUMNS.items()})
        frame.insert(0, "time", pd.to_datetime(hourly["time"]))
        frame.insert(0, "area", area)
        frames.append(frame)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def fetch_area_weather() -> pd.DataFrame:
    """Downloads the next hours of weather for every area in one request.

    Returns:
        Output of parse_forecast for config.AREA_ANCHORS.

    Raises:
        requests.RequestException: If Open-Meteo cannot be reached.
    """
    areas = list(config.AREA_ANCHORS)
    params = {
        "latitude": ",".join(f"{lat:.4f}" for lat, _ in config.AREA_ANCHORS.values()),
        "longitude": ",".join(f"{lon:.4f}" for _, lon in config.AREA_ANCHORS.values()),
        "hourly": HOURLY,
        "forecast_hours": FORECAST_HOURS,
        "timezone": "GMT",
    }
    return parse_forecast(fetch_json(config.WEATHER_URL, params, retries=2), areas)


def aqhi_plus(pm25: float | None) -> int | None:
    """Converts an hourly PM2.5 reading to BC's AQHI-Plus.

    Args:
        pm25: Fine particles in µg/m³, or None or NaN when unknown.

    Returns:
        The index (1 or more), or None when the reading is unknown.
    """
    if pm25 is None or pd.isna(pm25):
        return None
    return max(1, math.ceil(pm25 / 10))


def air_words(index: int) -> str:
    """Words an AQHI-Plus value, e.g. "moderate risk"."""
    return next(words for low, words in AIR_WORDS if index >= low)


def parse_air(payload: list[dict] | dict, areas: list[str]) -> pd.DataFrame:
    """Converts Open-Meteo's air-quality answer for several locations into one table.

    Args:
        payload: The JSON answer, one entry per location in the order
            requested (a single location comes back as one object).
        areas: The area names, in the same order as the locations.

    Returns:
        One row per area and hour: area, time (naive UTC) and pm2_5 (µg/m³).
    """
    if isinstance(payload, dict):
        payload = [payload]
    frames = [
        pd.DataFrame({"area": area, "time": pd.to_datetime(location["hourly"]["time"]),
                      "pm2_5": location["hourly"]["pm2_5"]})
        for area, location in zip(areas, payload)
    ]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["area", "time", "pm2_5"])


def fetch_area_air() -> pd.DataFrame:
    """Downloads the next hours of PM2.5 for every area in one request.

    Returns:
        Output of parse_air for config.AREA_ANCHORS.

    Raises:
        requests.RequestException: If Open-Meteo cannot be reached.
    """
    areas = list(config.AREA_ANCHORS)
    params = {
        "latitude": ",".join(f"{lat:.4f}" for lat, _ in config.AREA_ANCHORS.values()),
        "longitude": ",".join(f"{lon:.4f}" for _, lon in config.AREA_ANCHORS.values()),
        "hourly": "pm2_5",
        "forecast_hours": FORECAST_HOURS,
        "timezone": "GMT",
    }
    return parse_air(fetch_json(config.AIR_QUALITY_URL, params, retries=2), areas)


def add_air(weather: pd.DataFrame, air: pd.DataFrame) -> pd.DataFrame:
    """Adds each area's hourly PM2.5 to its weather.

    Args:
        weather: Output of parse_forecast.
        air: Output of parse_air; may be empty when air quality is unavailable.

    Returns:
        The weather with a pm2_5 column (NaN where it is unknown).
    """
    if weather.empty:
        return weather
    weather = weather.drop(columns="pm2_5", errors="ignore")
    if air.empty:
        return weather.assign(pm2_5=float("nan"))
    return weather.merge(air[["area", "time", "pm2_5"]], on=["area", "time"], how="left")


def next_hour(weather: pd.DataFrame, now: datetime) -> pd.DataFrame:
    """Sums up each area's weather over the next 60 minutes.

    Hourly values describe the hour that ends at their time, so the next 60
    minutes overlap the hour ending at the next full hour and the one after.
    The worse of the two is kept.

    Args:
        weather: Output of parse_forecast.
        now: The current time (naive UTC).

    Returns:
        One row per area with the columns of COLUMNS, plus pm2_5 (NaN when
        unknown) and dark (True if it is dark at some point of the hour).
    """
    if weather.empty:
        return pd.DataFrame()
    start = pd.Timestamp(now).ceil("h")
    hours = weather[(weather["time"] >= start) & (weather["time"] <= start + timedelta(hours=1))]
    if hours.empty:
        return pd.DataFrame()
    return _worst(hours, "area")


def _worst(rows: pd.DataFrame, by: str) -> pd.DataFrame:
    """Keeps the worst weather of each group: least warm, wettest, windiest.

    Args:
        rows: Rows of parse_forecast.
        by: The column to group on ("area" or "time").

    Returns:
        One row per group with the columns of COLUMNS, pm2_5 (NaN when
        unknown) and dark.
    """
    if "pm2_5" not in rows:
        rows = rows.assign(pm2_5=float("nan"))
    rows = rows.assign(severity=rows["code"].map(_code_severity))
    worst = rows.groupby(by).agg(
        temperature=("temperature", "min"),
        feels_like=("feels_like", "min"),
        precipitation=("precipitation", "max"),
        snowfall=("snowfall", "max"),
        wind=("wind", "max"),
        gusts=("gusts", "max"),
        visibility=("visibility", "min"),
        is_day=("is_day", "min"),
        pm2_5=("pm2_5", "max"),
    )
    worst["code"] = rows.sort_values("severity").groupby(by)["code"].last()
    worst["dark"] = worst["is_day"] == 0
    return worst.reset_index()


def _code_severity(code: float) -> int:
    """Ranks weather codes so the more dangerous one of two hours is kept."""
    if code in THUNDER_CODES:
        return 5
    if code in FREEZING_CODES:
        return 4
    if code in SNOW_CODES:
        return 3
    if code in FOG_CODES:
        return 2
    return 1 if code >= 51 else 0


def alerts(hour: pd.Series) -> list[Alert]:
    """Words the warnings for one area's next hour, the worst first.

    Args:
        hour: One row of next_hour.

    Returns:
        The warnings that apply. A single "good" entry when nothing needs
        care; a darkness tip is added either way.
    """
    found = []
    code = hour["code"]
    snowing = hour["snowfall"] > 0 or code in SNOW_CODES
    if code in THUNDER_CODES:
        found.append(Alert(DANGER, "⛈️", "Thunderstorm",
                           "Lightning and sudden downpours. Wait it out: dock the bike and take shelter."))
    if code in FREEZING_CODES:
        found.append(Alert(DANGER, "🧊", "Freezing rain",
                           "Roads and bike lanes can turn to ice. Take transit instead."))
    if snowing:
        level = DANGER if hour["snowfall"] >= HEAVY_SNOW_CM else CAUTION
        found.append(Alert(level, "🌨️", "Snow",
                           "Ride slowly, brake early and gently, and keep off painted lines and metal plates."))
    elif hour["temperature"] <= ICE_CELSIUS and code not in FREEZING_CODES:
        found.append(Alert(CAUTION, "🧊", "Ice possible",
                           "Near freezing: bridges, ramps and shaded paths can be icy. Slow down on them."))
    if hour["gusts"] >= STORM_GUSTS_KMH:
        found.append(Alert(DANGER, "🌬️", "Very strong wind",
                           f"Gusts up to {hour['gusts']:.0f} km/h can push you into traffic. Avoid riding."))
    elif hour["gusts"] >= WINDY_GUSTS_KMH:
        found.append(Alert(CAUTION, "💨", "Windy",
                           f"Gusts up to {hour['gusts']:.0f} km/h. Keep both hands on the handlebars "
                           "and slow down on bridges and by the water."))
    if not snowing and code not in FREEZING_CODES:
        if hour["precipitation"] >= HEAVY_RAIN_MM:
            found.append(Alert(CAUTION, "🌧️", "Heavy rain",
                               "Brakes work less well and drivers see less. Brake early, leave more room "
                               "and turn your lights on."))
        elif hour["precipitation"] >= RAIN_MM:
            found.append(Alert(CAUTION, "🌧️", "Rain",
                               "Wet roads: brake earlier and avoid painted lines, metal plates and leaves."))
    if code in FOG_CODES or hour["visibility"] < FOG_METRES:
        found.append(Alert(CAUTION, "🌫️", "Fog",
                           "Drivers may not see you. Turn your lights on and wear something bright."))
    if hour["temperature"] >= HOT_CELSIUS:
        found.append(Alert(CAUTION, "🥵", "Hot",
                           "Drink water, ride at an easy pace and rest in the shade."))
    found.extend(air_alerts(hour.get("pm2_5")))
    if hour["feels_like"] <= COLD_FEELS_LIKE:
        found.append(Alert(INFO, "🧤", "Cold",
                           f"Feels like {hour['feels_like']:.0f} °C. Wear gloves and cover your ears."))
    if not any(alert.level in (CAUTION, DANGER) for alert in found):
        found.insert(0, Alert(GOOD, "😎", "Good riding weather",
                              "No rain, ice or strong wind expected. Enjoy the ride."))
    if hour["dark"]:
        found.append(Alert(INFO, "🔦", "Dark",
                           "Turn your lights on and wear something bright so drivers see you."))
    # Worst first; "good" ranks with the tips, so it stays ahead of them.
    return sorted(found, key=lambda alert: -max(LEVELS.index(alert.level), LEVELS.index(INFO)))


def air_alerts(pm25: float | None) -> list[Alert]:
    """Words the air-quality warning for one hour, following BC's AQHI advice.

    Riding is a strenuous activity in the AQHI's terms. A moderate index is a
    tip for people with asthma or a heart or lung condition; high asks
    everyone to ride gently; very high (usually wildfire smoke) asks everyone
    to put off hard riding.

    Args:
        pm25: The hour's PM2.5 in µg/m³, or None or NaN when unknown.

    Returns:
        No warning for a low or unknown index, otherwise one.
    """
    index = aqhi_plus(pm25)
    if index is None or index < AIR_MODERATE:
        return []
    scale = f"Air quality {index} on BC's AQHI-Plus scale ({air_words(index)})"
    if index >= AIR_VERY_HIGH:
        return [Alert(DANGER, "🫁", "Very poor air",
                      f"{scale}, usually wildfire smoke. Put off hard riding or take transit; "
                      "people with asthma or a heart or lung condition should avoid it.")]
    if index >= AIR_HIGH:
        return [Alert(CAUTION, "🫁", "Poor air",
                      f"{scale}. Ride gently and cut the ride short if you cough or your throat hurts. "
                      "People with asthma or a heart or lung condition should put off hard riding.")]
    return [Alert(INFO, "🫁", "Moderate air",
                  f"{scale}. Fine for most riders; people with asthma or a heart or lung condition "
                  "should take it easy if they notice symptoms.")]


def worst_level(found: list[Alert]) -> str:
    """Returns the most serious level among some warnings."""
    return max((alert.level for alert in found), key=LEVELS.index, default=GOOD)


def area_outlook(weather: pd.DataFrame, now: datetime) -> pd.DataFrame:
    """Gives every area its next-hour weather, warnings and overall level.

    Args:
        weather: Output of parse_forecast.
        now: The current time (naive UTC).

    Returns:
        Output of next_hour with three more columns: alerts (a list of
        Alert), level (the worst of them) and sky (emoji and words).
    """
    hours = next_hour(weather, now)
    if hours.empty:
        return hours
    found = [alerts(row) for _, row in hours.iterrows()]
    return hours.assign(
        alerts=found,
        level=[worst_level(a) for a in found],
        sky=[" ".join(describe(code)) for code in hours["code"]],
    )


def headline(outlook: pd.DataFrame) -> tuple[str, str]:
    """Words one sentence for the whole network.

    Args:
        outlook: Output of area_outlook.

    Returns:
        A tuple (level, sentence), e.g. ("caution", "Rain in Kitsilano and
        East Van in the next hour: ...").
    """
    if outlook.empty:
        return INFO, "No weather forecast available right now."
    level = max(outlook["level"], key=LEVELS.index)
    if level in (GOOD, INFO):
        return level, "Good riding weather across the network in the next hour."
    concerned = outlook[outlook["level"] == level]
    titles = []
    for found in concerned["alerts"]:
        for alert in found:
            if alert.level == level and alert.title not in titles:
                titles.append(alert.title)
    where = (
        "across the network" if len(concerned) == len(outlook)
        else "in " + _join(sorted(concerned["area"]))
    )
    advice = next(a.advice for a in concerned["alerts"].iloc[0] if a.level == level)
    return level, f"{_join(titles)} {where} in the next hour. {advice}"


def _join(words: list[str]) -> str:
    """Joins words as "a", "a and b" or "a, b and c"."""
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def hourly_outlook(weather: pd.DataFrame, now: datetime, area: str | None = None) -> pd.DataFrame:
    """Rates each of the coming hours, for one area or the worst of all areas.

    Args:
        weather: Output of parse_forecast.
        now: The current time (naive UTC).
        area: An area name, or None for the worst value of any area.

    Returns:
        One row per coming hour: time (naive UTC, end of the hour), the
        columns of COLUMNS, dark, level and sky.
    """
    if weather.empty:
        return pd.DataFrame()
    rows = weather[weather["time"] > pd.Timestamp(now)]
    if area is not None:
        rows = rows[rows["area"] == area]
    if rows.empty:
        return pd.DataFrame()
    hours = _worst(rows, "time")
    hours["level"] = [worst_level(alerts(row)) for _, row in hours.iterrows()]
    hours["sky"] = [" ".join(describe(code)) for code in hours["code"]]
    return hours
