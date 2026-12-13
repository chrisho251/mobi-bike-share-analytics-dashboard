# Architecture

![Architecture](architecture.png)

The platform turns two public feeds into next-hour bike forecasts and
rebalancing suggestions for Mobi by Rogers, Vancouver's bike-share system.
It has four layers, each a single responsibility.

## 1. Data sources

| Source | Content | Cadence |
|---|---|---|
| Mobi GBFS 2.3 feed (`gbfs.kappa.fifteen.eu`) | `station_status`: bikes and free docks per station; `station_information`: name, location, capacity | status every 10 min; station metadata hourly |
| Open-Meteo forecast API | Hourly temperature, precipitation and wind for downtown Vancouver, one day back and two days ahead | hourly |
| Open-Meteo forecast and air-quality APIs (dashboard only) | The next 12 hours of weather and PM2.5 for each area, for the riding warnings | every 10 min, cached |
| City of Vancouver open data (dashboard only) | Public trees of seven allergy genera, bike routes, streets (City, non-City and one-way), parks, public art, museums and theatres | downloaded by hand with `python -m mobi.citydata`, kept in `src/mobi/data/` |

Weather and station metadata change slowly, so they are fetched at most once
per hour. This also keeps the shared GitHub runner IPs under Open-Meteo's
free-tier rate limit.

## 2. Scheduled pipeline

`python -m mobi.pipeline` runs one cycle. GitHub's own cron proved unreliable
for a new repository (one run in ten hours), so an external scheduler,
cron-job.org, calls the GitHub REST API (`workflow_dispatch`) every 10
minutes with a fine-grained token limited to this repository's Actions.

Each cycle runs these steps in order. A failing step is logged and does not
stop the next; the run is marked failed unless only weather failed.

1. **Ingest** (`ingest.py`): download, normalise and upsert. Snapshots are
   keyed by station and feed timestamp, so repeated runs never duplicate rows.
2. **Score** (`forecast.fill_actuals`): for forecasts whose target time has
   passed, store the observed bike count (nearest snapshot within 5 minutes).
3. **Train** (`features.py`, `forecast.train_model`), once a day: build one
   feature row per station snapshot of the last 28 days (current bikes,
   30/60-minute lags, local hour and weekday, weather now and in one hour,
   location, area) and fit a gradient-boosted regressor of the change in bikes
   over the next hour. The fitted model is stored in `model_store`; the runs
   in between reuse it and read only the last hour of snapshots, so the cost
   of a run stays flat as history grows. Training reads the whole 28 days,
   the largest read of the pipeline: retraining every hour used up Neon's free
   5 GB of monthly network transfer by 30 November, so it runs once a day. The
   stored model is compressed (about 70 KB instead of 900 KB), because every
   run reads it, and the per-station errors that choose the corrected forecast
   are averaged in the database.
4. **Forecast and correct** (`forecast.predict_next_hour`): log three
   forecasts per station.
5. **Prune** (`pipeline.prune_history`): delete snapshots older than 30 days
   and forecasts older than 14 days, measured from the newest snapshot, so
   the database stays within Neon's free tier.

### Forecasts and the correction step

| Forecast | Definition |
|---|---|
| Baseline | Bikes stay as they are now (persistence). |
| Model | Current bikes plus the model's predicted change, clipped to 0..capacity. |
| Corrected | The model at stations where it beat the baseline over the last 24 hours (at least 6 scored forecasts); the baseline elsewhere. |

The correction closes the loop between forecasts and outcomes: every forecast
is scored one hour later, and those scores decide, station by station, which
forecast is used next. A station where the model keeps failing is handed back
to the baseline automatically, and returned to the model once it improves.

Two alternatives were evaluated on real data and rejected:

- **Squared-error loss.** Most stations do not change within an hour (58 % of
  observations), and a mean-predicting model spread small changes everywhere:
  0.77 bikes error versus 0.65 for persistence. Absolute-error loss predicts
  the median change and matches persistence when there is no signal.
- **Additive bias correction** (adding each station's recent mean error):
  raised the error from 0.66 to 0.88 bikes, because the recent error is
  mostly noise when counts barely move.

## 3. Storage

Neon serverless Postgres 18, one database, six tables. All timestamps are
naive UTC; the dashboard converts to `America/Vancouver`.

| Table | Key | Written by | Notes |
|---|---|---|---|
| `stations` | `station_id` | ingest (overwrite) | name, lat, lon, capacity, area |
| `station_status` | `station_id`, `snapshot_time` | ingest (insert only) | history; kept 30 days |
| `weather_hourly` | `time` | ingest (overwrite) | forecasts are replaced by observations |
| `predictions_log` | `station_id`, `base_time` | forecast; `actual` filled by scoring | the evaluation record; kept 14 days |
| `model_runs` | `model_version` | forecast | held-out error of model and baseline per training run |
| `model_store` | `name` | forecast (overwrite) | the current model, pickled, with its scikit-learn version |

The same schema runs on SQLite for tests and the simulation. When
`DATABASE_URL` is not set, every component uses the simulation database
(`simulation/data/mobi_sim.db`); setting it switches to live data. The
pipeline refuses to write live snapshots into the simulation database.

## 4. Dashboard

A Gradio app (`mobi.app`) reads the database only and refreshes every 60
seconds. Query results are cached for one pipeline cycle of 10 minutes and
renewed 90 seconds after each run starts, so the database is read once per
cycle however many pages are open, while the pipeline's run keeps it awake
anyway. Refreshing from the database every minute kept Neon awake whenever a
page was open, which spends the free plan's compute hours.

The page has two parts, one per audience, and an Admin tab. Labels avoid the
team's jargon ("van loads" and "bikes to move", not "trips" or "rebalancing"),
because the first readers outside the team did not follow it. An area filter
above the tabs applies to all of them except Plan a ride:

| Tab | Panels | Audience |
|---|---|---|
| Bike inventory › Right now | headline numbers (no bikes, no free docks, money lost today, bikes to move next hour); station map by state (no bikes, few bikes, OK, few free docks, no free docks), filterable; next five van loads; tomorrow's plan. "Full list of bike moves, and settings": summary, all van loads, stations expected to run out. Controls: map filter, problem, van capacity, van loads possible | operations staff |
| Bike inventory › Plan ahead | tomorrow's rain and expected riding; rain effect by part of the day; stations ranked by money lost in 7 days; weekday flow maps, net flow and fill level by area and hour | planner |
| Riding safely | next-hour verdict for the city; per-area weather, air quality and warnings; hay fever card; station map coloured by its area's verdict or by allergy trees nearby, with bike routes and sights; the next 8 hours; riding tips. Controls: map colours, map layers | riders |
| Plan a ride | the next hour at both ends; up to four routes compared (length, time, share on bike routes and on busy streets, allergy trees in flower, sights); route map with the sights near the routes. Controls: from and to station, swap | riders |
| Bike inventory › One station | one station's bikes and forecasts, and the forecast it uses. Controls: station, period, forecasts shown | both |
| Admin | status board (data age, completeness, stations, weather, model vs baseline, scoring backlog, database size); snapshots collected per day; stations reporting; forecast accuracy panels (error versus the baseline, predicted versus actual, error per hour and by area, training runs, forecast used per station). Controls: period or custom dates | data team, operations |

**Riding safely** (`safety.py`). One Open-Meteo request returns the next 12
hours for the seven area anchors. The next 60 minutes overlap two hourly values
(each describes the hour before its time), and the worse of the two counts.
Fixed thresholds turn it into warnings: rain from 0.2 mm (heavy from 4 mm),
any snow (dangerous from 1 cm an hour), ice possible at 1 °C or less, wind
gusts from 40 km/h (dangerous from 60), fog under 1 km visibility,
thunderstorms and freezing rain (dangerous), heat from 30 °C, darkness. The
worst warning sets the area's verdict. The forecast does not go through the
database: it costs no Neon quota and stays up when the database is down.

A second Open-Meteo request returns PM2.5 for the same areas, from its
air-quality model. It is shown on BC's AQHI-Plus scale (PM2.5 in µg/m³ divided
by 10, rounded up): 4 to 6 adds a tip for people with asthma or a heart or lung
condition, 7 to 10 asks riders to ride gently, above 10 (usually wildfire
smoke) is dangerous. Without it, the weather warnings work as before.

**Hay fever** (`allergy.py`). Vancouver has no free measured pollen count, and
Open-Meteo's pollen forecast covers Europe only. The dashboard names the
allergy trees that usually flower this month (hazel, alder, cedar, cottonwood,
birch, willow and oak, January to June) and counts them within 200 m of each
station in the City's public tree inventory. Out of season it counts all of
them and says which start next.

**City data** (`citydata.py`). Trees, bike routes, sights and streets change a
few times a year, so they are kept as files in `src/mobi/data/` (about 3.4 MB,
2.2 MB of it streets) and updated by running `python -m mobi.citydata`. The
map draws the bike routes as two line traces (all-ages routes and the rest),
which keeps the map about 270 KB with every layer on.

**Plan a ride** (`routes.py`). The planner needs no routing service: it joins
the City's 17,000 street blocks, the roads the City does not run (Stanley Park
Drive, the bridges; not the highways) and its bike routes, including the
off-street paths, into one network. Line ends within 8 m meet at one corner,
which links the bike routes to the streets. Each way is an all-ages bike
route, another bike route, a quiet street or a busy street (arterials and
collectors without a bike route). There is no free live traffic feed for
Vancouver, so the street type stands in for traffic. The network is built once
per process (about a second) and a ride takes about 0.1 s (Dijkstra in
Python, four times):

- most direct: metres only;
- calmest: a metre costs 1.0 on all-ages routes, 1.15 on other bike routes,
  1.3 on quiet streets and 2.5 on busy ones, and 1.5 times more on one-way
  streets, whose direction the data does not give;
- fewest allergy trees: the calmest costs, plus 30 m for each tree in flower
  within 15 m;
- most scenic: the calmest costs, with the Seaside route, greenways,
  off-street paths and ways near parks 40 % cheaper.

Routes that come out the same are shown once. Stations more than 300 m from
the network cannot be routed, which today means UBC, whose campus roads are
not in the City's data.

**Money lost** (`planning.station_losses`). A station's rentals per hour are
the bikes riders took (drops of 1 to 7 bikes between snapshots) divided by the
hours it had a bike. Times the hours it stood empty, that gives the rentals it
missed, priced at the $3 CAD minimum fare. A snapshot with neither bikes nor docks
counts as out of service, not empty. Snapshots miss trips made between them, so
the amounts are a lower bound.

**Tomorrow's plan** (`planning.rain_effects`, `planning.tomorrow_plan`). Riding
activity in rainy and dry hours over the last 14 days is compared for four parts
of the day (morning commute 7 to 10, midday 10 to 16, evening commute 16 to 19,
evening 19 to 23); a part needs at least 2 hours of the day with rain to be
measured. Tomorrow's hourly Open-Meteo forecast marks the wet parts, and the
plan keeps commute shifts, moves a midday van to maintenance on wet middays,
lowers the priority of the West End and Stanley Park stations in rain, and
shortens wet evenings.

Suggested moves follow these rules, all on the corrected forecast and within
2 km:

- A station is short under 15 % full and is topped up toward 30 %. Short
  stations take bikes from the nearest full stations first, then from the
  nearest other stations over 55 % full; a giving station keeps half its
  capacity.
- A station is full over 90 % full and is emptied toward 70 %. Bikes it still
  has to lose after refilling short stations go to the nearest stations under
  50 % full, up to 50 %.
- Moves from the same station are grouped into van loads of at most 20 bikes
  (`actions.VAN_CAPACITY`, an assumption to set to the real fleet's).

The at-risk table lists the emptiest short stations first, then the fullest
full stations.

The Plan ahead tab also shows bike flows on weekdays over the last 7 days:
a morning map, an evening map and net flow by area and hour. A flow is the
change between two snapshots, so it is a lower bound. Changes of 8 bikes or
more (`queries.VAN_JUMP`, taken to be vans) and changes across collection gaps
are left out. The Admin tab's database size tile compares the real size
with Neon's limit and checks that old rows are being deleted.

## Hosting

The dashboard runs as a free Render web service with a read-only database
role ([deploy-render.md](deploy-render.md)). On the free plan it sleeps after
15 minutes without visitors and takes up to a minute to wake. Collection is
not affected: the pipeline runs on GitHub Actions, so data keeps arriving
while the dashboard sleeps, and a local `python -m mobi.app` against the same
database shows the same live data.

## Simulation

`simulation/` generates weeks of synthetic history (real station locations,
commute and leisure patterns, rain effects, Poisson noise, rebalancing vans)
into a separate SQLite file, and replays the forecast loop over it exactly as
it runs live. It exists to develop and validate the forecasting code before
the live history is long enough. It never writes to the production database.
