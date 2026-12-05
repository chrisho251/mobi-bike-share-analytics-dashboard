"""Summarises scored forecasts for the forecast accuracy panels of the Admin tab.

Every function here is pure: it takes the output of queries.forecast_errors()
(error sums per 10-minute target time and area) and returns a smaller frame.
Keeping sums instead of means lets any selection of areas and dates be
combined into an exact mean without reading single forecasts again.
"""

import pandas as pd

ALL_AREAS = "All areas"
FORECASTS = ("baseline", "model", "corrected")
# Window of the "versus baseline" trend. A full day, because errors are far
# higher in the afternoon than at night.
TREND_WINDOW = "24h"
# The trend starts once this much of the window is filled.
TREND_MIN_HOURS = 6
PERIODS = {"Last 24 hours": 1, "Last 3 days": 3, "Last 7 days": 7, "Last 14 days": 14}
CUSTOM_PERIOD = "Custom dates"


def select_errors(
    errors: pd.DataFrame, area: str, period: str, start: str | None = None, end: str | None = None
) -> pd.DataFrame:
    """Keeps the rows of one area and period.

    Args:
        errors: Output of queries.forecast_errors().
        area: An area name, or ALL_AREAS.
        period: A key of PERIODS, or CUSTOM_PERIOD.
        start: First Vancouver date of a custom period (YYYY-MM-DD). None means
            no lower limit.
        end: Last Vancouver date of a custom period, included. None means no
            upper limit.

    Returns:
        The selected rows.
    """
    if errors.empty:
        return errors
    time = errors["time"]
    keep = pd.Series(True, index=errors.index)
    if area != ALL_AREAS:
        keep &= errors["area"] == area
    if period == CUSTOM_PERIOD:
        dates = time.dt.strftime("%Y-%m-%d")
        if start:
            keep &= dates >= start[:10]
        if end:
            keep &= dates <= end[:10]
    else:
        # Anchored on the newest score of the network, so every area shows the
        # same window.
        keep &= time > time.max() - pd.Timedelta(days=PERIODS[period])
    return errors[keep]


def mean_errors(errors: pd.DataFrame) -> pd.Series:
    """Returns the mean absolute error of each forecast, plus the count n."""
    total = errors[["n", *FORECASTS]].sum()
    result = total[list(FORECASTS)] / total["n"]
    result["n"] = total["n"]
    return result


def by_hour(errors: pd.DataFrame) -> pd.DataFrame:
    """Returns columns hour, baseline, model, corrected (mean absolute error)."""
    grouped = errors.assign(hour=errors["time"].dt.floor("h")).groupby("hour")[["n", *FORECASTS]].sum()
    return grouped[list(FORECASTS)].div(grouped["n"], axis=0).reset_index()


def by_area(errors: pd.DataFrame) -> pd.DataFrame:
    """Returns columns area, baseline, model, corrected (mean absolute error)."""
    grouped = errors.groupby("area")[["n", *FORECASTS]].sum()
    return grouped[list(FORECASTS)].div(grouped["n"], axis=0).reset_index()


def versus_baseline(errors: pd.DataFrame) -> pd.DataFrame:
    """Compares the model and corrected errors with the baseline over time.

    The raw error rises and falls with the time of day, which hides whether
    the forecasts improve. Dividing by the baseline's error over the same 24
    hours removes that cycle.

    Args:
        errors: Selected error sums, not empty.

    Returns:
        Columns time, model and corrected: the percentage by which the error
        over the previous 24 hours is above (worse) or below (better) the
        baseline's. Starts TREND_MIN_HOURS after the first score.
    """
    sums = errors.groupby("time")[list(FORECASTS)].sum().sort_index()
    rolling = sums.rolling(TREND_WINDOW).sum()
    rolling = rolling[rolling.index >= rolling.index[0] + pd.Timedelta(hours=TREND_MIN_HOURS)]
    rolling = rolling[rolling["baseline"] > 0]
    trend = rolling[["model", "corrected"]].div(rolling["baseline"], axis=0).sub(1).mul(100)
    return trend.reset_index()


def first_and_last_day(errors: pd.DataFrame) -> tuple[pd.Series, pd.Series] | None:
    """Returns the mean errors of the first and the last 24 hours.

    Args:
        errors: Selected error sums.

    Returns:
        Two outputs of mean_errors, or None if the selection spans less than
        two days, when the windows would overlap.
    """
    first, last = errors["time"].min(), errors["time"].max()
    day = pd.Timedelta(days=1)
    if last - first < 2 * day:
        return None
    return mean_errors(errors[errors["time"] < first + day]), mean_errors(errors[errors["time"] > last - day])


def predicted_and_actual(errors: pd.DataFrame) -> pd.DataFrame:
    """Returns the total bikes predicted one hour earlier and observed.

    Args:
        errors: Selected error sums.

    Returns:
        Columns time, actual, pred_baseline and pred_corrected: bikes summed
        over the stations scored at that time.
    """
    columns = ["actual", "pred_baseline", "pred_corrected"]
    return errors.groupby("time")[columns].sum().sort_index().reset_index()
