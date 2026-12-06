# Work in progress

What is left to do, and findings worth keeping. Last updated 6 December
2026.

The course submission was due on 29 November. The report
(`docs/report.docx`) was finished that day with a business analysis section
and references. On 5 and 6 December the dashboard was redesigned around a
dispatcher's day: four tabs, Today, Plan Ahead, Station and Admin.

## To do

### Urgent

- [ ] **Merge `feat/daily-accuracy` now.** Pull request 4 was closed without
  merging on 29 November, so `accuracy_daily` is not on `main`. Forecasts are
  kept 14 days, and the first ones are deleted from about 6 December: every
  day without the merge loses a day of accuracy history for good. It
  conflicts with `main` in `README.md`, `docs/architecture.md` and `app.py`;
  its table belongs in the Admin tab's "Forecast accuracy" panel now.

### Live dashboard

- [ ] **Deploy the redesign** (`fe93a8d` and `25ceed3`), then open every tab on
  the live site. The planning module (fares lost, rain effect, tomorrow's plan)
  has not yet run against live data.
- [ ] **Confirm the public link works.** `mobi-dashboard.onrender.com` accepted
  connections but never answered on 28 November (that address is a guess from
  `render.yaml`). Free Render services sleep, so wake it before showing it.
- [ ] **Check Neon's usage page.** Going over the free limits (5 GB of network
  transfer or 100 compute-hours a month) suspends the database, which would
  stop the pipeline and take the live dashboard down. See "Cut Neon network
  transfer" below.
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
- [ ] **Delete merged branches.** `feat/bounded-history`,
  `feat/rebalance-full-stations`, `feat/db-size-and-flows` and
  `integrate/audience-and-flows` are fully in `main`.

### Follow-ups to recent changes

- [ ] **Cut Neon network transfer.** The pipeline probably reads more than the
  free 5 GB a month (estimates under Findings). Compare with Neon's usage page
  first, then retrain once a day instead of hourly, and read less in each run,
  for example by scoring in SQL. Daily retraining changes what the README, the
  architecture page and the dashboard text say.
- [ ] **Estimate what the dashboard itself uses.** The transfer estimates cover
  the pipeline only. Open dashboard pages also read from Neon and keep it awake;
  the redesign added queries for the Plan Ahead tab.
- [ ] **Check the size tile against Neon's console.** The tile is now on the
  Admin tab. `pg_database_size` may not match the figure Neon applies its limit
  to. Neon says deletes also fail at the limit, so retention could not recover
  from a full database: act on the tile's 70 % warning.
- [ ] **Check the load time of the flow charts on Neon.** They are now under
  "Weekday patterns" on the Plan Ahead tab. Their query took 4.2 s on 21 days
  of simulated data in SQLite; results are cached for 10 minutes.
- [ ] **Run the dashboard tests in CI.** Two tests in `tests/test_flows.py`
  need Gradio and are skipped by a plain `uv run pytest`, which is what the CI
  workflow on `chore/ci-tests` runs.
- [ ] **Real van capacity.** `actions.VAN_CAPACITY` is set to 20 as a guess.
  Set it to what Mobi's vans carry. The "Mobi's own van moves" statistic below
  can estimate it.
- [ ] **Check the fares-lost figure.** `planning.FARE_CAD` prices each missed
  rental at C$3, Mobi's pay-per-ride price as written in the code. Confirm the
  price, and say on the dashboard that members' rides are priced the same.
- [ ] **E-bike statistics, once there is history.** Needs `feat/service-stats`
  merged first. After a week or two: e-bike availability over the day, the hours
  each station has no e-bike, and whether e-bikes run out faster than classic
  bikes.

### Needs time or a decision

- [ ] **Check whether the live model is useful (mid-December).** With 3–4 weeks
  of live data, compare live accuracy and update the README's Results table. If
  the model only matches the baseline, the features need work.
- [ ] **Area filter on the rest of the dashboard.** The area dropdown now sits
  in the header and filters Today, the top of Plan Ahead and the Admin tab's
  forecast accuracy. It does not filter the weekday patterns, the heatmap, the
  dry-against-rain chart or pipeline health.
- [ ] **Better trips, if dispatchers use them.** Trips that collect from more
  than one station, and drop-offs ordered as a route.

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
