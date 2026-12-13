# Work in progress

What is left to do, and findings worth keeping. Last updated 12 December
2026.

The course submission was due on 29 November. The report
(`docs/report.docx`) was finished that day with a business analysis section
and references. On 5 and 6 December the dashboard was redesigned around a
dispatcher's day. On 6 December, for the pitch to the Applied Research Centre
on 9 December, it was split into two parts, Bike inventory (for Mobi staff)
and Riding safely (for riders, with weather warnings), and Neon's use was cut.
That work was squashed onto `main` the same day as commit `8d9bee4`.

The pitch deck's last slide proposes six rider features: hay fever, air
quality, traffic, bike routes, sights and views, and an AI guide. They are
being built on `feat/rider-features`, which starts from `main`; see "Rider
features from the pitch" below.

## To do

### Urgent

- [ ] **Merge `feat/daily-accuracy` now.** Pull request 4 was closed without
  merging on 29 November, so `accuracy_daily` is not on `main`. Forecasts are
  kept 14 days, and the first ones are deleted from about 6 December: every
  day without the merge loses a day of accuracy history for good. It
  conflicts with `main` in `README.md`, `docs/architecture.md` and `app.py`;
  its table belongs in the Admin tab's "Forecast accuracy" panel now.

### Live dashboard

- [x] **Merge and deploy `feat/riding-safely`.** It was squashed onto `main`
  on 6 December (`8d9bee4`), and Render redeploys on every push to `main`.
  `main` has three fixes since: overdue forecasts, UBC station labels and the
  layout.
- [ ] **Open every tab on the live site.** The planning module (money lost,
  rain effect, tomorrow's plan) and the redesign of 5 December have not yet
  been checked against live data.
- [x] **The public link works.** It is `mobi-dashboard-egfw.onrender.com`
  (from `docs/deploy-render.md`), not the guess `mobi-dashboard.onrender.com`.
  On 6 December it answered after a 62-second cold start: wake it a minute
  before showing it.
- [ ] **Check Neon's usage page.** Neon suspended the database on
  30 November ("exceeded the quota"); the pipeline has run again since the
  monthly reset on 1 December. Find out which limit was hit (5 GB of network
  transfer or 100 compute-hours a month) and check this month's use.
- [ ] **Check the code from a fresh clone of `main`.** The check passed on
  28 November, before the redesign, with uv and with pip on Windows; macOS and
  Linux are untested.

### Branches still to merge

- [ ] **`chore/ci-tests`** runs `pytest` on every pull request and push to
  main, and makes `uv run pytest` work without extras (the `dev` group gets
  scikit-learn). Neither is on `main` yet: `main` only has `pipeline.yml`. It
  now conflicts with `main` in `docs/tech-stack.md`.
- [ ] **`feat/service-stats`** (e-bike counts, hours each station was empty or
  full, whether at-risk alerts came true) conflicts with `main` in `README.md`,
  `docs/architecture.md`, `docs/run-with-simulation.md`, `app.py` and
  `queries.py`. The e-bike counts are only collected once this is merged.

### Housekeeping

- [x] **Remove leftover files.** `neon.ts`, `package.json`,
  `package-lock.json`, `src/test/` and `src/scripts/` were removed on
  29 November.
- [x] **Delete merged branches.** `feat/bounded-history`,
  `feat/rebalance-full-stations`, `feat/db-size-and-flows`,
  `integrate/audience-and-flows` and `feat/riding-safely` were deleted on
  13 December, locally and on GitHub. `feat/riding-safely` was squashed, so
  git did not show it as merged; a trial merge into its squash commit
  (`8d9bee4`) added nothing.

### Follow-ups to recent changes

- [x] **Cut Neon network transfer** (`feat/riding-safely`). The model is
  retrained once a day instead of hourly and stored compressed (69 KB instead
  of 866 KB on simulated data), the trust rule is averaged in SQL, and scoring
  reads fewer snapshots.
- [x] **Stop open dashboard pages keeping Neon awake** (`feat/riding-safely`).
  Queries are cached for one 10-minute pipeline cycle, renewed 90 seconds after
  each run starts, so pages read while the pipeline keeps Neon awake anyway.
- [ ] **Compute hours are still tight.** A run every 10 minutes keeps Neon
  awake about 5.5 minutes in 10, roughly 99 compute-hours a month at the
  smallest size against a limit of 100. Check the figure on Neon's usage page
  after the changes; if it is over, run every 15 minutes or move off the free
  plan.
- [ ] **Check the size tile against Neon's console.** The tile is on the
  Admin tab. `pg_database_size` may not match the figure Neon applies its limit
  to. Neon says deletes also fail at the limit, so retention could not recover
  from a full database: act on the tile's 70 % warning.
- [ ] **Check the load time of the flow charts on Neon.** They are under
  "Weekday patterns" in Bike inventory › Plan ahead. Their query took 4.2 s on 21 days
  of simulated data in SQLite; results are cached for 10 minutes.
- [ ] **Run the dashboard tests in CI.** Two tests in `tests/test_flows.py`
  need Gradio and are skipped by a plain `uv run pytest`, which is what the CI
  workflow on `chore/ci-tests` runs.
- [ ] **Real van capacity.** `actions.VAN_CAPACITY` is set to 20 as a guess.
  Set it to what Mobi's vans carry. The "Mobi's own van moves" statistic below
  can estimate it.
- [ ] **Check the fares-lost figure.** `planning.FARE_CAD` prices each missed
  rental at $3 CAD, Mobi's pay-per-ride price as written in the code. Confirm the
  price, and say on the dashboard that members' rides are priced the same.
- [ ] **E-bike statistics, once there is history.** Needs `feat/service-stats`
  merged first. After a week or two: e-bike availability over the day, the hours
  each station has no e-bike, and whether e-bikes run out faster than classic
  bikes.

### Needs time or a decision

- [ ] **Check whether the live model is useful (mid-December).** With 3–4 weeks
  of live data, compare live accuracy and update the README's Results table. If
  the model only matches the baseline, the features need work.
- [ ] **Area filter on the rest of the dashboard.** The area dropdown sits in
  the header and filters Right now, the top of Plan ahead, Riding safely and
  the Admin tab's forecast accuracy. It does not filter the weekday patterns, the heatmap, the
  dry-against-rain chart or pipeline health.
- [ ] **Better trips, if dispatchers use them.** Trips that collect from more
  than one station, and drop-offs ordered as a route.

### Riding safely

- [ ] **Weather per station, not per area.** Warnings use one forecast per
  area (six points). A finer grid, about 2.5 km like the weather models, would
  need a point per grid cell with stations; per station (about 260 points)
  would exceed Open-Meteo's free 10,000 calls a day if fetched every 10 minutes.
- [ ] **Darkness starts an hour late.** Open-Meteo's hourly `is_day` still says
  day at 17:00 in December, though the sun sets around 16:15. Compute sunset
  instead if it matters.
- [ ] **Link weather to the bikes to move.** Rain next hour means fewer
  rentals, so some refills can wait. Tomorrow's plan already uses the rain
  effect; the "Right now" screen does not.

### Rider features from the pitch (`feat/rider-features`)

From the last slide of the pitch deck. None of these needs the database:
data that do not change are kept as files in the repository, and live data
are fetched and cached the way the weather warnings are, so Neon's quota is
not touched. The order is the build order.

**Step 1: on the Riding safely tab, with free data only** (built 12 December,
not yet merged)

- [x] **Air quality.** `safety.py` adds Open-Meteo's PM2.5 for each area (same
  area points, same 10-minute cache) as BC's AQHI-Plus, the hourly PM2.5
  divided by 10 and rounded up. It shows in the area table, the hourly tiles
  and the map, and warns from 4 (a tip for people with asthma or a heart or
  lung condition), 7 (ride gently) and above 10 (dangerous).
- [x] **Hay fever.** `allergy.py` names the allergy trees usually in flower
  this month and counts them within 200 m of each station. The trees are the
  ones UBC names for the Lower Mainland (alder, birch, willow, cottonwood,
  oak, cedar) plus hazel; maples are left out. A card lists the stations with
  the most, and the map can colour stations by them. Out of season (July to
  December) it counts every allergy tree and says which start next.
- [x] **Bike routes.** The City's bikeways on the map, all-ages routes in
  dark blue.
- [x] **Sights.** Parks, public art still in place, and museums, galleries
  and theatres (latest cultural-spaces survey, 2020) on the map.
- [ ] **Check the flowering months.** The months in `allergy.POLLEN_TREES`
  follow the order local allergists give (hazel, alder, birch, oak) and UBC's
  February-to-June season, but no month-by-month calendar for Vancouver was
  found. Aerobiology Research Laboratories, which counts pollen in Canada,
  may have one.
- [ ] **Air quality is a model.** Open-Meteo's PM2.5 for North America comes
  from a global model on a coarse grid. Compare it with Environment Canada's
  measured AQHI for Metro Vancouver during the next smoke event, or switch to
  that.
- [ ] **Update the City data now and then.** `python -m mobi.citydata`
  downloads the trees, bike routes, sights and streets again into
  `src/mobi/data/` (13 December: 20,037 trees, 3,765 bike route segments,
  801 sights, 17,908 street blocks).
- [ ] **Map size.** With bike routes and sights on, the map is about 270 KB
  and is sent again at every one-minute refresh. Check that it loads quickly
  on a phone; if not, simplify the route lines or leave sights off by
  default.

**Step 2: a route planner** (built 13 December, not yet merged)

- [x] **Plan a ride between two stations.** A "Plan a ride" tab. `routes.py`
  plans on the City's own streets and bike routes, so no routing service, key
  or extra licence is needed (OpenRouteService was the plan). It compares up
  to four routes (calmest, most direct, fewest allergy trees in flower, most
  scenic) by length, time, share on bike routes and on busy streets, trees in
  flower within 15 m and sights within 100 m, and shows the next hour's
  verdict and air quality at both ends.
- [x] **Traffic.** No free live traffic feed for Vancouver was found; TomTom,
  HERE and Google sell one. Busy streets (arterials and collectors without a
  bike route) stand in for traffic, and the calmest route avoids them.
- [ ] **Recommend a route from the rider's preferences.** The tab shows up to
  four fixed routes and marks none. Let riders say what matters (avoid busy
  streets, hay fever, scenery, how much longer than the direct route they
  accept), combine that into one set of costs in `routes.py`, and mark that
  route "Recommended for you". The AI guide (step 3) would then turn a
  sentence into these same preferences.
- [ ] **UBC.** The City's data stops at the campus, so the 17 UBC stations
  cannot be routed. OpenStreetMap has the campus roads (ODbL licence: credit,
  and share-alike for a changed copy of the data).
- [ ] **One-way streets.** The City lists 314 one-way blocks but not their
  direction, so calm routes avoid them and the card warns about them on the
  others. OpenStreetMap has the direction.
- [ ] **Hills.** Not counted, and Vancouver has steep ones (Cambie, Main,
  Burrard south of the bridge). The City's `elevation-points` dataset could
  give each block a slope.
- [ ] **Check the route weights with riders.** The costs in `routes.py` (busy
  street 2.5 times a bike route, 30 m per tree in flower, scenic ways 40 %
  cheaper) are first guesses. The scenic route rarely takes the long way
  along the whole Seawall, because 40 % does not make up for the distance.

**Step 3: an AI guide**

- [ ] **Answer "which route from A to B is more pleasant?"** Claude, calling
  the route planner (`routes.plan`), weather and air-quality checks as tools.
  The planner is built (step 2); this still needs an Anthropic API key, which
  costs money for each question.

**Before a company takes it over**

- [ ] **Licences for commercial use** (Chris's data-source check). The City of
  Vancouver's open data and Environment Canada's data allow commercial use
  with credit. Open-Meteo's free plan is non-commercial only, which already
  applies to the weather warnings. The route planner uses only the City's
  data, so it adds no new licence.

### More statistics

- [x] **Where bikes flow from and to.** Weekday morning and evening maps of the
  stations that lose and gain bikes, and net flow by area and hour. Labelled a
  lower bound: a pickup and a return in the same 10 minutes cancel out.
- [x] **Rain against riding by part of the day.** The Plan Ahead tab measures
  the rain effect for each part of the day over the last 14 days and applies it
  to tomorrow's forecast.
- [ ] **Mobi's own van moves.** A jump of about 8 or more bikes within 10
  minutes is almost certainly a van, not riders. Counting these shows where and
  when Mobi already rebalances, and roughly how much a van carries. It would
  also test the flow maps' van threshold (`queries.VAN_JUMP`, 8 bikes, a guess):
  smaller van moves currently count as riders.
- [ ] **Weather in more detail.** Activity against temperature and rain amount,
  and weekdays against weekends.
- [ ] **Where the model wins and loses.** Error by time of day, by how full the
  station was and by station size, plus how many stations the correction
  currently trusts the model at.
- [ ] **Look into `free_bike_status`.** It lists about 2,160 bikes and may give
  every bike's position, which would mean fleet size and bikes in use. Check
  what it contains first.

## Findings

- **Neon suspended the database on 30 November** with "Your account or project
  has exceeded the quota". The pipeline failed from 18:20 UTC (11:20 in
  Vancouver) until the monthly reset on 1 December. A suspended database also
  stopped the dashboard from starting, which it now does without one.

- **`last_reported` is not usable.** Every station's `last_reported` equals
  the feed's own timestamp, so the provider fills in the current time. It
  cannot reveal a station that stopped reporting and is not stored. A station
  that drops out of the feed is already visible on the Admin tab.
- **Vancouver no longer changes its clocks.** The time zone database
  (tzdata 2026.6) has British Columbia on UTC-7 all year since March 2026.
  The code uses that database, so local times are right, but anything written
  assuming a winter offset of UTC-8 is not.
- **About 16 % of docked bikes are e-bikes** (311 of 1,893 on 24 November).
  The simulation uses the same share.
- **Neon's free limits** (its plans page, 28 November): 1 GB of storage per
  project, 5 GB of network transfer and 100 compute-hours a month. Earlier notes
  that say 0.5 GB of storage are out of date.
- **Estimated Neon use, not measured.** The pipeline's reads, from simulated
  data: about 0.34 GB a day for scoring and choosing forecasts, plus 0.24 GB for
  hourly retraining now, rising to 1.1 GB with 28 days of history. At today's
  0.6 GB a day, 5 GB lasts about 9 days. A run every 10 minutes also keeps the
  database awake for roughly 94 compute-hours a month, if it idles after 5
  minutes at the smallest size.
- **Free data for the rider features** (checked 12 December):
  - Open-Meteo's air-quality API returns hourly PM2.5 for Vancouver (3 to
    9 µg/m³ that day). Its pollen values are empty here: they cover Europe
    only. No free measured pollen count for Vancouver was found, which
    matches the literature review (pollen data are scarce in Canada).
  - Vancouver's public tree inventory (`public-trees`) has 184,190 trees with
    genus and coordinates, including 609 alders, 1,742 birches, 8,971 oaks,
    2,351 plane trees, 7,937 ashes, 6,756 hornbeams and 231 hazels.
  - Vancouver's `bikeways` dataset has 3,774 segments with their geometry, an
    all-ages-and-abilities flag and the speed limit.
  - Vancouver's open data also has 751 public art pieces, 1,942 cultural
    spaces and 218 parks.
  - Environment Canada's AQHI observations and forecasts for Metro Vancouver
    areas are free through `api.weather.gc.ca`.
