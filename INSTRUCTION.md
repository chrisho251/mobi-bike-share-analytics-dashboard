# Mobi rebalancing dashboard: setup guide

This guide takes a new team member from an empty machine to:

- **Part A**: the project running locally, first on simulated data, then on live data.
- **Part B**: the live data pipeline running every 10 minutes in the cloud.
- **Part C**: the public dashboard on Render.

Part A needs no accounts. Parts B and C use free tiers only: Neon, GitHub
Actions, cron-job.org and Render. None of them should ask for a credit card.
If one does, stop and check before going on.

Plan on about 30 minutes for Part A (most of it is waiting for the simulation
replay), 30 minutes for Part B and 20 minutes for Part C.

## How the pieces fit

```
Mobi GBFS feed ─┐
                ├─> pipeline (GitHub Actions, every 10 min) ─> Neon Postgres ─> dashboard (Render)
Open-Meteo ─────┘          ▲
                           └── started by cron-job.org
```

- `python -m mobi.pipeline` does one cycle. It stores station status and
  weather, scores forecasts made an hour ago, retrains the model once a day
  and logs new forecasts.
- `python -m mobi.app` is the Gradio dashboard. It only reads the database.
- `DATABASE_URL` decides which database every component uses. When it is not
  set, everything runs on the local simulation database
  (`simulation/data/mobi_sim.db`).

---

## Part A: run it locally

### A1. Install the tools

| Tool | Why | How to check |
|---|---|---|
| Git | clone the repository | `git --version` |
| uv | installs Python 3.12 and the exact package versions | `uv --version` |

Install uv once:

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Close and reopen the terminal so `uv` is on the PATH.

To use plain pip instead of uv, follow `INSTALL.md`, option B, in the
repository. The rest of this guide uses uv.

### A2. Get the code and install dependencies

```bash
git clone https://github.com/chrisho251/mobi-bike-share-analytics-dashboard.git
cd mobi-bike-share-analytics-dashboard
uv sync --all-extras
```

`uv sync` reads `uv.lock`, downloads Python 3.12 if needed, creates `.venv/`
and installs every package at its pinned version, including the forecasting
model, the dashboard and pytest. Run all later commands from the repository
folder.

### A3. Check the installation

```bash
uv run pytest
```

Expected result: all tests pass (41 at the time of writing) in under a minute.
The tests use temporary SQLite databases and need no network.

### A4. Run on simulated data

First make sure no `DATABASE_URL` is set, otherwise the dashboard connects to
the live database instead:

```powershell
Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue   # PowerShell
```

```bash
unset DATABASE_URL                                           # bash
```

Also check that there is no `.env.local` file in the repository folder, or
that it has no `DATABASE_URL` line.

Then generate the history, replay the forecasts and start the dashboard:

```bash
uv run python simulation/generate.py   # 21 days of synthetic snapshots, about 20 s
uv run python simulation/replay.py     # trains, forecasts and scores, 6 to 9 min
uv run python -m mobi.app              # dashboard on http://localhost:7860
```

Open http://localhost:7860. A grey **Simulated data** badge next to the title
confirms the data source. Stop the server with `Ctrl+C`.

The simulation is seeded, but by default it ends at the current time. To get
exactly the numbers in the README results table, fix the end time:

```bash
uv run python simulation/generate.py --end "2026-11-29 22:50"
uv run python simulation/replay.py
```

For a quick look, generate 3 days (`--days 3`). The replay then takes about a
minute, but with so little history the model barely beats the baseline.

`docs/run-with-simulation.md` walks through every dashboard tab on simulated
data.

### A5. Run locally on live data (optional)

You need a Postgres connection string, either your own from Part B1 or one a
teammate shares privately. Never commit it.

Create a file named `.env.local` in the repository folder. Git ignores this
file.

```
DATABASE_URL=postgresql://<user>:<password>@<host>/<database>?sslmode=require
```

Then:

```bash
uv run python -m mobi.pipeline   # one collection cycle; creates the tables on first run
uv run python -m mobi.app
```

The banner is gone and the map shows the live network. On a new, empty
database, a single run gives a snapshot and "no change" forecasts only:

- the model starts after about two hours of snapshots collected every 10
  minutes;
- forecasts are scored one hour after they are made.

Part B does this collection for you.

To switch back to the simulation, remove the line from `.env.local`.

---

## Part B: the live data pipeline

### B1. Create the database on Neon

1. Sign up at https://neon.tech (the GitHub login works) and create a project.
   Pick the region closest to Vancouver, for example AWS US West (Oregon).
2. On the project dashboard, open **Connect**. Choose the default branch, the
   `neondb` database and the owner role, and keep **Connection pooling** on.
3. Copy the connection string. It looks like
   `postgresql://neondb_owner:<password>@ep-xxxx-pooler.<region>.aws.neon.tech/neondb?sslmode=require`.
   The `-pooler` part of the host matters, because the pipeline and the
   dashboard open short connections.

You do not need to create tables. The first pipeline run creates all six:
`stations`, `station_status`, `weather_hourly`, `predictions_log`,
`model_runs` and `model_store`.

The free plan stops all writes at 1 GB per project. The pipeline deletes old rows on its
own: snapshots after 30 days, forecasts after 14 days. The database stays near
100 MB. The **Database size** tile on the Admin tab shows the current
size.

### B2. Put the repository on your GitHub account

Fork the repository, or push your clone to a new repository of your own. The
workflow file `.github/workflows/pipeline.yml` comes with it.

### B3. Give GitHub Actions the database

1. In the repository on GitHub, open **Settings → Secrets and variables →
   Actions → New repository secret**.
2. Name: `DATABASE_URL`. Value: the connection string from B1.
3. Save.

### B4. Run the pipeline once by hand

1. Open the **Actions** tab. If GitHub asks, enable workflows for the fork.
2. Choose **pipeline → Run workflow → main → Run workflow**.
3. After 1 to 2 minutes the run should be green. In the step
   `uv run python -m mobi.pipeline`, the log shows one line per step, such as
   `stations: 262 rows`, `status: 262 rows` and `predict: 262 rows`. The counts
   vary with the network.

If it fails with a connection error, check the secret: no quotes or spaces
around it, and it must end in `sslmode=require`.

### B5. Schedule it every 10 minutes with cron-job.org

The workflow has its own `schedule`, but GitHub does not guarantee scheduled
runs. On this project they were often hours late. An external trigger is
reliable, and the built-in schedule stays as a fallback.

**Create a GitHub token that can only start this workflow:**

1. GitHub → your avatar → **Settings → Developer settings → Personal access
   tokens → Fine-grained tokens → Generate new token**.
2. Name it, for example `mobi-cron`. Pick an expiry date after the project
   ends.
3. **Repository access → Only select repositories**, then pick this
   repository.
4. **Permissions → Repository permissions → Actions → Read and write.** Leave
   everything else at "No access".
5. Generate the token and copy it. GitHub shows it only once.

**Create the cron job:**

1. Sign up at https://cron-job.org and choose **Create cronjob**.
2. URL:
   `https://api.github.com/repos/<owner>/<repo>/actions/workflows/pipeline.yml/dispatches`
   with your GitHub user name and repository name.
3. Schedule: every 10 minutes.
4. In **Advanced**:
   - Request method: `POST`
   - Headers:
     - `Authorization: Bearer <the token>`
     - `Accept: application/vnd.github+json`
     - `X-GitHub-Api-Version: 2022-11-28`
   - Request body: `{"ref":"main"}`
5. Save, then use **Test run**. GitHub answers `204 No Content` when the run
   was accepted. A new run appears on the Actions tab within seconds.

| Answer | Meaning |
|---|---|
| `401` | The token is wrong or expired. |
| `403` | The token lacks Actions: Read and write. |
| `404` | The owner, repository or workflow file name in the URL is wrong. |
| `422` | The body is not `{"ref":"main"}`. |

### B6. Check that data is flowing

Wait about 30 minutes, then:

- the Actions tab shows a run every 10 minutes;
- with `.env.local` pointing at the same database, the dashboard's
  **Monitoring** tab shows "Latest data" under 15 minutes old and green tiles.

After about two hours the model trains for the first time. After a day the
**Forecast accuracy** section of the Admin tab has scores for every hour.

---

## Part C: the public dashboard on Render

The dashboard only reads, so give it a read-only database role. Then a leaked
Render setting cannot change the data.

### C1. Create a read-only role in Neon

The tables must already exist, which they do after the first pipeline run in
B4. In the Neon console open **SQL Editor**, pick the same branch and database,
and run this with your own long random password:

```sql
CREATE ROLE dashboard_ro LOGIN PASSWORD 'replace-with-a-long-random-password';
GRANT USAGE ON SCHEMA public TO dashboard_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO dashboard_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO dashboard_ro;
```

Build its connection string from the B1 string. Keep the host (with
`-pooler`), the database name and `?sslmode=require`. Replace only the user
and the password:

```
postgresql://dashboard_ro:<password>@<same-host>/<same-database>?sslmode=require
```

If the password contains characters such as `@`, `:` or `/`, URL-encode them,
or choose a password made of letters and digits.

Optional check from your machine:

```bash
DATABASE_URL="<the string above>" uv run python -c "from mobi import queries; print(queries.pipeline_status())"
```

### C2. Create the web service

1. Sign up at https://render.com with GitHub.
2. Choose **New → Blueprint** and connect your repository. Render reads
   `render.yaml` and proposes one web service, `mobi-dashboard`, on the
   **Free** plan.
3. When asked for `DATABASE_URL`, paste the read-only string from C1.
4. Choose **Apply**. The first build takes 3 to 5 minutes. It installs
   `requirements-dashboard.txt`, a lighter set without scikit-learn, which only
   the pipeline needs.

To create the service by hand instead, choose **New → Web Service**:

| Setting | Value |
|---|---|
| Runtime | Python |
| Build command | `pip install -r requirements-dashboard.txt` |
| Start command | `python -m mobi.app` |
| Instance type | Free |
| Environment variables | `PYTHON_VERSION=3.12`, `DATABASE_URL=<read-only string>` |

Render sets `PORT` itself, and the app reads it.

### C3. Check the public link

Open the `https://<service-name>.onrender.com` address Render shows. Check
that:

- there is no Simulated data badge next to the title;
- the header shows data from the last 10 to 20 minutes;
- every tab loads, the three under Bike inventory included;
- the Admin tiles are green.

### Free plan behaviour

- The service sleeps after about 15 minutes without visitors. The next visit
  wakes it in up to a minute. Open the link a few minutes before a demo or
  grading.
- Neon also pauses when idle, so the first query after a quiet period takes a
  few seconds longer.
- Every push to `main` redeploys the dashboard automatically.

---

## Keeping it running, and shutting it down

- **Token expiry.** The cron job stops working when the GitHub token expires.
  Runs then fail with `401` in the cron-job.org history. Create a new token
  (B5) and update the header.
- **Dependencies.** After changing `pyproject.toml`, run `uv lock` and the two
  `uv export` commands listed under Development in the README. Otherwise the
  pip requirement files drift from the lock file.
- **Shutting down after the project:**
  1. delete the cron-job.org job;
  2. revoke the GitHub token;
  3. suspend or delete the Render service;
  4. optionally delete the Neon project.

  GitHub's own fallback schedule keeps running until you disable the workflow
  on the Actions tab.

## Troubleshooting

| Problem | Fix |
|---|---|
| `No simulation data yet` when starting the dashboard | Run A4: `generate.py`, then `replay.py`. |
| The dashboard shows live data when you wanted the simulation | `DATABASE_URL` is set in the terminal or in `.env.local`. See A4. |
| `python -m mobi.pipeline` stops with "points at the simulation database" | By design: live data never goes into the simulation. Set `DATABASE_URL` first (A5). |
| `ModuleNotFoundError: No module named 'mobi'` | Run commands through `uv run`, from the repository folder. |
| Port 7860 already in use | Stop the other server, or set `PORT`: `$env:PORT = "7861"` (PowerShell) or `PORT=7861 uv run python -m mobi.app` (bash). |
| `weather failed` in a pipeline log | Open-Meteo was briefly unreachable. Weather is optional, and the next run retries. |
| Render build fails | Check that `PYTHON_VERSION` is `3.12`. |
| Render shows the Simulated data badge | `DATABASE_URL` is missing in the Render **Environment** settings. Add it and redeploy. |
| `permission denied for table` on Render | Run the `GRANT` statements of C1 again on the right database. |
| The site works but the data is old | The pipeline stopped, not the dashboard. Check the Actions runs and the cron-job.org history. |
