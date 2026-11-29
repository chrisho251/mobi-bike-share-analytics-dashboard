# Mobi bike-share rebalancing dashboard

[![pipeline](https://github.com/chrisho251/mobi-bike-share-analytics-dashboard/actions/workflows/pipeline.yml/badge.svg)](https://github.com/chrisho251/mobi-bike-share-analytics-dashboard/actions/workflows/pipeline.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)

Next-hour bike availability forecasts and rebalancing suggestions for
[Mobi by Rogers](https://www.mobibikes.ca/), Vancouver's bike-share system.

Bike-share stations drift out of balance during the day: commuters empty the
residential stations in the morning and fill Downtown, then reverse it in the
evening. The dashboard is for Mobi's **dispatchers**: their vans can only fix a
few stations an hour, so they need to know which ones will run empty or full next. This project collects
the state of all 261 stations every 10 minutes, forecasts each station's bike
count one hour ahead, checks every forecast against what happened, and turns
the result into a list of bike moves.

![Architecture](docs/architecture.png)

## What it does

- **Collects** the Mobi GBFS feed every 10 minutes and Open-Meteo weather every
  hour into Postgres. Writes are idempotent, so a repeated run never creates
  duplicates.
- **Forecasts** the bikes at every station 60 minutes ahead, three ways: a
  persistence baseline (no change), a gradient-boosted model, and a corrected
  forecast that uses the model only at stations where it beat the baseline
  over the last 24 hours.
- **Scores itself.** One hour after each forecast, the observed count is
  stored next to it, and the dashboard tracks the error per hour, per area and
  per training run.
- **Suggests van trips.** Stations forecast to drop below 15 % full are topped
  up from the nearest stations with spare bikes within 2 km, full stations
  first. Stations forecast over 90 % full are emptied into nearby stations
  with room, so riders can return bikes. Moves from the same station are
  grouped into trips of up to 20 bikes.
- **Shows where bikes go.** Morning and evening maps of the stations that lose
  and gain bikes on weekdays, on the Demand Patterns tab.
- **Runs offline** on a simulated network with real station locations, so the
  dashboard and the forecasting code can be explored without credentials.

## Dashboard

Six tabs, refreshed every minute. An area filter applies to the first four;
each tab adds its own controls (station state, risk, van capacity and number of
trips, date range, station and forecast).

| Tab | For | Shows |
|---|---|---|
| Live Overview | dispatcher | station map coloured by fill level; empty and full stations over 24 h |
| Next-Hour Actions | dispatcher | the problem and the first action in words; suggested van trips; stations at risk, each with a suggested action |
| Forecast Accuracy | data team | error versus the baseline over time; predicted versus actual bikes; error per hour and per area for any dates; every training run; error per day since collection began; which forecast each station uses now |
| Station Explorer | both | one station's bikes over 1 to 7 days with the forecasts made an hour earlier, and which forecast it uses |
| Demand Patterns | planning | fill level by area and hour of day; activity in dry and rainy hours |
| Monitoring | operations | status tiles (data age, completeness, stations, weather, model, scoring); data collected per day; stations reporting |

## Quick start

```bash
git clone https://github.com/chrisho251/mobi-bike-share-analytics-dashboard.git
cd mobi-bike-share-analytics-dashboard
uv sync --all-extras

uv run python simulation/generate.py   # synthetic history, ~20 s
uv run python simulation/replay.py     # forecasts and scores, 6 to 9 min
uv run python -m mobi.app              # http://localhost:7860
```

Required libraries (Python 3.12; exact versions are pinned in `uv.lock` and
`requirements.txt`, and installed by the commands above):

| Library | Used for |
|---|---|
| pandas, numpy | data handling |
| SQLAlchemy, psycopg | Postgres and SQLite access |
| requests | reading the feeds |
| python-dotenv | reading `.env.local` |
| scikit-learn | the forecasting model |
| gradio, plotly | the dashboard |
| pytest | tests (development only) |

This runs everything on simulated data. [INSTALL.md](INSTALL.md) covers pip
installation, live data and troubleshooting.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | the simulation database | Postgres (`postgresql://...`) or SQLite (`sqlite:///path.db`). Read from the environment or from `.env.local`. Setting it switches every component to that database. |
| `PORT` | `7860` | Port of the dashboard. |

The collector (`python -m mobi.pipeline`) refuses to run against the
simulation database, so live and synthetic data never mix.

## Deployment

All services below have free tiers.

| Part | Service | Setup |
|---|---|---|
| Database | [Neon](https://neon.tech) Postgres | Create a project and copy the pooled connection string. |
| Pipeline | GitHub Actions (`.github/workflows/pipeline.yml`) | Add the repository secret `DATABASE_URL`. |
| Schedule | [cron-job.org](https://cron-job.org) | Every 10 minutes, `POST https://api.github.com/repos/<owner>/<repo>/actions/workflows/pipeline.yml/dispatches` with body `{"ref":"main"}` and headers `Authorization: Bearer <token>` and `Accept: application/vnd.github+json`. Use a fine-grained token scoped to this repository with *Actions: read and write* only. |
| Dashboard | [Render](https://render.com) web service | Build command `pip install -r requirements-dashboard.txt`, start command `python -m mobi.app`, environment variable `DATABASE_URL` (a read-only database role is recommended). |

The workflow also has its own cron schedule as a fallback. GitHub does not
guarantee scheduled runs, and on this repository they arrived hours late,
which is why an external trigger is used.

## How the forecast works

The model predicts the change in bikes over the next hour from the current
count, the counts 30 and 60 minutes earlier, the local hour and weekday, the
weather now and in one hour, and the station's location and area. It is a
scikit-learn `HistGradientBoostingRegressor` with absolute-error loss: most
stations do not change within an hour, and a median-predicting model falls
back to "no change" where it finds no signal. Early stopping sizes the model to
the data available. The pipeline retrains it once an hour on the last 28 days
of snapshots, and reuses the stored model in the runs between.

The corrected forecast is chosen per station from the last 24 hours of scored
forecasts: the model where its error was lower than the baseline's, the
baseline elsewhere. A station where the model keeps failing is handed back to
the baseline automatically. Adding each station's recent mean error to the
model was tested first and rejected, because it raised the error from 0.66 to
0.88 bikes. [docs/architecture.md](docs/architecture.md) has the details.

## Results

Mean absolute error in bikes, 60 minutes ahead; lower is better.

**Simulated network**, 21 days replayed as if live, with the model retrained
daily (`simulation/replay.py`, run of 28 November 2026):

| Week | Baseline | Model | Corrected | Corrected vs baseline |
|---|---|---|---|---|
| 1 | 1.069 | 1.020 | 1.024 | -4.3 % |
| 2 | 1.108 | 1.007 | 1.015 | -8.4 % |
| 3 | 1.090 | 0.992 | 0.998 | -8.4 % |

**Live network**, 22 to 28 November 2026: model error on held-out data versus the
baseline, over 483 training runs, from the pipeline logs.

| Period | Runs | Model vs baseline |
|---|---|---|
| First model (squared error), to 23 Nov 21:45 | 170 | 23 % worse |
| Redesigned model, first two days (to 25 Nov 14:30) | 244 | 0.8 % worse |
| Redesigned model, retrained hourly (from 25 Nov 14:30) | 69 | 0.1 % worse |

The large step is a change of method made by the team after the logged scores
showed the first model failing, not the model learning. Since then the model is
level with the baseline, which it does not yet beat: most stations do not change
within an hour. The Forecast Accuracy tab shows the live scores of the forecasts
themselves.

## Project structure

```
src/mobi/
  config.py      endpoints, constants, database selection
  db.py          schema (7 tables), engine, upsert
  ingest.py      GBFS and Open-Meteo collection
  features.py    feature building (lags, target, calendar, weather)
  forecast.py    training, forecasting, correction, scoring
  summary.py     daily accuracy record, kept after forecasts are deleted
  pipeline.py    one collection, forecasting and pruning cycle (entry point)
  actions.py     rebalancing rules
  accuracy.py    summaries of scored forecasts (dashboard)
  queries.py     read-only, cached dashboard queries
  app.py         Gradio dashboard (entry point)
simulation/      synthetic network generator and forecast replay
tests/           pytest suite
docs/            architecture, tech stack, simulation walkthrough
```

## Development

```bash
uv run pytest     # all tests, on temporary SQLite databases, no network
```

After changing dependencies in `pyproject.toml`, refresh the lock file and the
pip requirements:

```bash
uv lock
uv export --format requirements-txt --all-extras --no-dev --no-hashes -o requirements.txt
uv export --format requirements-txt --extra app --no-dev --no-hashes -o requirements-dashboard.txt
```

`requirements-dashboard.txt` is the lean set the hosted dashboard installs.

[docs/tech-stack.md](docs/tech-stack.md) lists the libraries and why each was
chosen.

## Data sources

- Station data: Mobi by Rogers
  [GBFS feed](https://gbfs.kappa.fifteen.eu/gbfs/2.3/mobi/en/gbfs.json).
- Weather: [Open-Meteo](https://open-meteo.com/), licensed under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- Map tiles: © [OpenStreetMap](https://www.openstreetmap.org/copyright)
  contributors.
