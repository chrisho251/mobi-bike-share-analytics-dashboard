# Mobi bike-share rebalancing dashboard

[![pipeline](https://github.com/chrisho251/mobi-bike-share-analytics-dashboard/actions/workflows/pipeline.yml/badge.svg)](https://github.com/chrisho251/mobi-bike-share-analytics-dashboard/actions/workflows/pipeline.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)

Next-hour bike availability forecasts and rebalancing suggestions for
[Mobi by Rogers](https://www.mobibikes.ca/), Vancouver's bike-share system.

**Live dashboard:** https://mobi-dashboard-egfw.onrender.com (free hosting: it
sleeps after 15 minutes without visitors, so the first load can take up to a
minute. Data collection keeps running in the meantime.)

Bike-share stations drift out of balance during the day: commuters empty the
residential stations in the morning and fill Downtown, then reverse it in the
evening. The dashboard is for Mobi's **dispatchers**: their vans can only fix a
few stations an hour, so they need to know which ones will run empty or full next. This project collects
the state of every station (262 in November 2026) every 10 minutes, forecasts each station's bike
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
- **Says which bikes to move.** Stations forecast to drop below 15 % full are topped
  up from the nearest stations with spare bikes within 2 km, full stations
  first. Stations forecast over 90 % full are emptied into nearby stations
  with room, so riders can return bikes. Moves from the same station are
  grouped into van loads of up to 20 bikes.
- **Puts a price on empty stations.** Each station's rentals per hour while it
  has bikes, times the hours it stood empty, gives the rentals it missed,
  priced at the $3 CAD minimum fare. Stations are ranked by money lost, not by
  fill level.
- **Plans tomorrow around the rain.** The change in riding in rainy hours is
  measured for each part of the day and applied to Open-Meteo's forecast for
  tomorrow, which gives a plan in words: which shifts to keep, when to move a
  van to maintenance, which stations to deprioritise.
- **Shows where bikes go.** Morning and evening maps of the stations that lose
  and gain bikes on weekdays, under "Plan ahead".
- **Warns riders about the weather.** For each area of the city, the next
  hour's forecast becomes a verdict (good to ride, ride with care, avoid
  riding) with advice for rain, snow, ice, wind, fog, darkness and air
  quality. It reads Open-Meteo directly, so it keeps working if the database
  is down.
- **Helps riders with hay fever.** It names the allergy trees that usually
  flower this month and counts them within 200 m of each station, from the
  City of Vancouver's tree inventory. The station map can also show the
  City's bike routes and sights (parks, public art, museums and theatres).
- **Plans rides between two stations** on the City's streets and bike
  routes, and compares the calmest, the most direct, the one past the fewest
  allergy trees in flower and the most scenic: length, time, share on bike
  routes and on busy streets, trees in flower and sights along the way.
- **Runs offline** on a simulated network with real station locations, so the
  dashboard and the forecasting code can be explored without credentials.

## Dashboard

Two parts, one for each audience, and an Admin tab for the technical detail,
refreshed every minute. An area filter at the top applies to all of them
except Plan a ride.

| Tab | For | Shows |
|---|---|---|
| Bike inventory › Right now | Mobi's operations staff | four headline numbers (stations with no bikes, with no free docks, money lost today, bikes to move next hour); a station map by state; the next five van loads in words; tomorrow's plan from the weather forecast. "Full list of bike moves, and settings" opens every van load, the stations expected to run out and the controls (problem, van capacity, van loads possible) |
| Bike inventory › Plan ahead | planners | tomorrow's rain by hour with the riding expected; how rain changes riding in each part of the day; the 20 stations that lost the most money in 7 days; weekday flow maps and fill level by area and hour |
| Bike inventory › One station | both | one station's bikes over 1 to 7 days with the forecasts made an hour earlier, and which forecast it uses |
| Riding safely | riders | the verdict for the next hour across the city; a card per area with its weather, air quality and warnings; a hay fever card (allergy trees in flower, stations with the most nearby); a station map coloured by its area's verdict or by allergy trees nearby, with bike routes and sights; the next 8 hours; tips before every ride |
| Plan a ride | riders | pick two stations; up to four routes between them on a map, compared by length, time, share on bike routes and on busy streets, allergy trees in flower and sights along the way; the next hour's verdict and air quality at both ends |
| Admin | data team, operations | status tiles (data age, completeness, stations, weather, model, scoring, database size); data collected per day; stations reporting; forecast accuracy (error versus the baseline over time, predicted versus actual, error per hour and area, training runs, forecast used per station) |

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
the data available. The pipeline retrains it once a day on the last 28 days
of snapshots, and reuses the stored model in the runs between. A training run
reads the whole 28 days, so retraining daily keeps Neon's network transfer
within the free plan.

The corrected forecast is chosen per station from the last 24 hours of scored
forecasts: the model where its error was lower than the baseline's, the
baseline elsewhere. A station where the model keeps failing is handed back to
the baseline automatically. Adding each station's recent mean error to the
model was tested first and rejected, because it raised the error from 0.66 to
0.88 bikes. [docs/architecture.md](docs/architecture.md) has the details.

## Results

Mean absolute error in bikes, 60 minutes ahead; lower is better.

**Simulated network**, 21 days replayed as if live, with the model retrained
daily. The simulation is seeded, so these commands reproduce the table exactly:
`simulation/generate.py --end "2026-11-29 22:50"`, then `simulation/replay.py`.

| Week | Baseline | Model | Corrected | Corrected vs baseline |
|---|---|---|---|---|
| 1 | 1.086 | 1.056 | 1.058 | -2.6 % |
| 2 | 1.106 | 1.011 | 1.022 | -7.6 % |
| 3 | 1.114 | 1.005 | 1.016 | -8.8 % |

**Live network**, 22 to 29 November 2026: model error on held-out data versus the
baseline, over 502 training runs, from the `model_runs` table.

| Period | Runs | Model vs baseline |
|---|---|---|
| First model (squared error), to 23 Nov 21:45 | 172 | 25 % worse |
| Redesigned model, first two days (to 25 Nov 14:30) | 244 | 0.8 % worse |
| Redesigned model, retrained hourly (from 25 Nov 14:30) | 86 | 0.2 % worse |

The large step is a change of method made by the team after the logged scores
showed the first model failing, not the model learning. Since then the model is
level with the baseline, which it does not yet beat: most stations do not change
within an hour. The Forecast accuracy section of the Admin tab shows the live scores of the forecasts
themselves.

[docs/business-analysis.md](docs/business-analysis.md) turns a week of live data
into findings and recommendations for Mobi's operations.

## Repository structure

```
.
├── src/mobi/              the application package (Python)
│   ├── config.py          feed URLs, constants, choice of database
│   ├── db.py              schema of the 6 tables, engine, idempotent upsert
│   ├── ingest.py          collection from the GBFS feed and Open-Meteo
│   ├── features.py        model features: lags, target, calendar, weather
│   ├── forecast.py        training, next-hour forecasts, correction, scoring
│   ├── pipeline.py        one collection and forecasting cycle (entry point)
│   ├── actions.py         rebalancing rules: stations at risk, van loads
│   ├── accuracy.py        summaries of scored forecasts for the dashboard
│   ├── planning.py        money lost per station; rain effect and tomorrow's plan
│   ├── safety.py          next-hour weather and air-quality warnings, per area
│   ├── allergy.py         hay fever: trees in flower, allergy trees near stations
│   ├── citydata.py        City of Vancouver trees, bike routes, sights, streets
│   ├── data/              those datasets, downloaded by citydata.py
│   ├── routes.py          ride planner on the City's streets and bike routes
│   ├── queries.py         read-only, cached queries behind the dashboard
│   └── app.py             Gradio dashboard (entry point)
├── simulation/            offline network: generator, replay, station list
├── tests/                 pytest suite on temporary SQLite databases
├── docs/                  business analysis, architecture, deployment, report
├── .github/workflows/     the scheduled pipeline job (GitHub Actions)
├── pyproject.toml         project metadata and dependency groups
├── uv.lock                exact versions of every dependency
├── requirements*.txt      the same pins for pip (full set, and dashboard only)
├── render.yaml            Render Blueprint for the hosted dashboard
└── INSTALL.md             step-by-step installation and troubleshooting
```

| Folder | Role |
|---|---|
| `src/mobi/` | All production code. The pipeline (`pipeline.py`) writes to the database; the dashboard (`app.py`) only reads from it. Both run from the same modules, so the forecasts shown are the ones the pipeline logged. |
| `simulation/` | `stations.csv` holds the real station locations and capacities. `generate.py` writes three weeks of synthetic bike counts and weather into `simulation/data/` (git-ignored), and `replay.py` runs the forecast loop over them as if live. Used to develop without credentials and to reproduce the results. |
| `tests/` | Unit and integration tests for collection, features, forecasting, actions, accuracy and flows. `conftest.py` builds a small synthetic network, so the tests need no network access. |
| `docs/` | `business-analysis.md` (what the data says about the rebalancing problem, recommendations and KPIs), `architecture.md` and `architecture.png` (how data moves), `deploy-render.md` (hosting the dashboard), `run-with-simulation.md` (tour of the dashboard on simulated data), `tech-stack.md` (libraries and why), `report.docx` (project report). |
| `.github/workflows/` | `pipeline.yml` runs `python -m mobi.pipeline` every 10 minutes against the database in the `DATABASE_URL` secret. |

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
- Weather and air quality: [Open-Meteo](https://open-meteo.com/), licensed
  under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- Street trees, bike routes, streets, parks, public art and cultural spaces:
  [City of Vancouver Open Data](https://opendata.vancouver.ca/). Contains
  information licensed under the Open Government Licence – Vancouver.
- Map tiles: © [OpenStreetMap](https://www.openstreetmap.org/copyright)
  contributors.
