# SATIM Payment Anomaly Intelligence Platform

A full-stack platform for monitoring merchants' electronic payment activity, detecting
operational anomalies with an integrated AI engine, explaining them in plain language, and
helping SATIM operators prioritise and act (triage queue, forecast, critical email alerts,
PDF report, value case, dashboard assistant).

- **`frontend/`**: operator web console (React + Vite + shadcn/ui), served by nginx.
- **`backend/`**: FastAPI + SQLModel API, plus a Debezium/Kafka → Python worker → Feast data pipeline.
- **PostgreSQL** (local Docker): source records, cleaned data, Feast offline/online stores and registry.
- **`data/`**: official CSVs; only training transactions and labels are imported on first start.
- **AI engine** (`backend/src/technocraft_backend/ml/`): statistical evidence engine + deep-ensemble consensus that detects and explains anomalies; its results are served by the anomaly endpoints.
- **Mailpit** (local Docker): catches the critical-alert emails in a web inbox, so tests never reach real mailboxes.
- Optional **[Ask the dashboard](docs/assistant.md)** assistant: read-only PostgreSQL Q&A using LangChain (disabled by default). The prototype uses Gemini (needs a Google API key); the production target is a local open-source LLM hosted at SATIM.

Everything runs locally with one command. No cloud account, external identity service or remote database is needed (the optional assistant calls Gemini, and real email delivery needs an SMTP server).

```
TechnoCraft/
├── compose.yaml          # postgres, kafka, connect, initialize, backend, worker, profiling, detection, intraday, insights, mailpit, frontend
├── compose.simulation.yaml  # disposable replay backend for the regular dashboard (section 2)
├── .env.example          # copy to .env (private; never committed)
├── data/                 # official CSVs (shared, read-only)
├── backend/              # Python project (uv): src/technocraft_backend, tests, db/bootstrap.sql, Dockerfile
│   ├── src/technocraft_backend/ml/   # AI engine (models, explanations, forecasting)
│   ├── notebooks/        # executed model benchmarks + figures
│   ├── artifacts/        # results of the last engine run (scores, incidents, model selection)
│   └── outputs/          # y_pred_anomalies.csv (prediction file)
├── frontend/             # React app: src/, Dockerfile, nginx.conf
└── docs/                 # architecture, API guide, validation, Decision Log, feature audit
    ├── models/           # AI engine: model report, metrics, decision log, anomaly types (D2)
    ├── technical/        # chosen stack + timestamped decision log (D4, LaTeX + PDF)
    ├── business/         # B1–B4 business pack with traceability (D5, LaTeX + PDF)
    └── presentation/     # pitch deck for the final demonstration (D6, open index.html)
```

## 1. Run it

**Requirements:** Docker Engine with Docker Compose v2+. Nothing else is needed for the containers (Node and Python are only needed for local development).

```bash
cp .env.example .env        # first time only, then edit the two secrets (see below)
docker compose up -d --build --wait
```

Then open **http://127.0.0.1:8080** and sign in with the `API_TOKEN` value from `.env`.

First-time `.env` setup: set `API_TOKEN` (at least 16 characters) and `POSTGRES_PASSWORD`, then put the same password in the five `*_DATABASE_URL` lines (URL-encoded if it has special characters). Generate values with:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # API_TOKEN
python3 -c "import secrets; print(secrets.token_hex(16))"       # POSTGRES_PASSWORD
```

> The password is applied only when the PostgreSQL volume is **first created**. Changing it later in `.env` does not change the existing database. To start over, run `docker compose down -v`, which **deletes all local data**.

> On Ubuntu with the **snap** Docker package, the Compose command may be `docker-compose` or `snap run docker.compose` instead of `docker compose`. Every `docker compose …` command in this README works the same with `docker-compose …`.

What happens on start: PostgreSQL, Kafka and Kafka Connect start first. Then the one-shot `initialize` service creates the schema, imports the official training CSVs (only into an empty database), fits the preprocessing artifact, sets up Feast and registers the Debezium connector. It exits with code 0, which is expected. After that the API, the worker and the web console start. The worker then cleans and publishes the snapshot in the background. The header badge shows **Catching up** until this finishes (a few minutes), then **Live**. Expected totals once caught up: **24,582** source transactions, **24,429** clean transactions, **153** duplicates and **1,890** labels.

| Service | Address (localhost only) |
| --- | --- |
| **Web console** | **http://127.0.0.1:8080** |
| Backend API | http://127.0.0.1:8000 (also reachable as `/api/*` through the console) |
| PostgreSQL | `127.0.0.1:55432`, database `technocraft`, user `postgres` |
| Kafka / Kafka Connect | `127.0.0.1:59092` / `http://127.0.0.1:18083` |
| Mailpit (alert email inbox) | http://127.0.0.1:8025 |

Everyday commands:

```bash
docker compose ps -a                                  # service states
docker compose logs --tail=50 -f worker backend       # follow processing / API logs
docker compose stop                                   # stop, keep data
docker compose up -d --wait                           # resume
docker compose up -d --build --wait frontend          # rebuild only the web console
docker compose exec backend uv run --frozen --no-dev technocraft status   # pipeline counts
```

Data is kept in the Docker volumes `technocraft_postgres-data` and `technocraft_kafka-data` between runs.

## 2. Web console: features

The main console uses PostgreSQL by default. The Overview, Transactions, and merchant pages update as the CDC worker cleans incoming payments. Intraday predictions compare activity so far with the same time on comparable days in Africa/Algiers. They refresh every minute and appear as provisional. The daily detector confirms completed merchant-days after midnight and the configured grace period. Forecasts and detailed root-cause analysis are generated in the background from completed runs. Select `DETECTION_RESULTS_SOURCE=artifacts` explicitly to inspect the saved evaluation results for September 1 through November 13, 2026.

| # | Feature | Where | Backend endpoints |
| --- | --- | --- | --- |
| 1 | **Network overview**, built for the analyst's first 10 seconds: situation banner (all quiet / some merchants need a look / action needed, with the largest network incident in plain words); 4 KPIs vs the previous equal-length period (transactions, accepted value, rejection rate, merchants with problems); **Needs attention** (top 3 open incidents with owner and DZD at stake); network activity vs expected (normal band, holidays, days with 3+ merchants flagged); **Export report** button | `/` | `/ops/overview` |
| 2 | **Global filters**: merchant, date range (calendar + presets: 7/14/30/90 days, whole dataset, test period), category, payment channel, status and data split (train/test/live). Reset button with active-filter count, and removable filter chips. Clicking a breakdown bar applies that filter. On the overview, merchant and data split filter the engine's merchant-day scores directly; payment channel and status narrow it to the merchants with matching transactions in the period (a note says so), because a merchant-day score covers all of a merchant's payments. | every screen | `/filters`, `/ops/overview` |
| 3 | **Merchant directory**: health ring (100 = behaves as usual), status (Healthy / Under watch / Needs action, clickable counters), daily-transactions sparkline with flagged days, unusual days, latest problem, search, CSV export; least healthy first | `/merchants` | `/ops/merchants` |
| 4 | **Merchant detail**: health and KPIs vs previous period, activity against its own expected band (click a flagged day), unusual episodes with headline, owner and impact, 7-day outlook, **hour × day activity map**, printable brief, profiling group | `/merchants/:id` | `/ops/merchants/{id}`, `/forecast`, `/profiling/merchants/{id}` |
| 5 | **Transaction explorer**: filtered, sortable, paginated table with quality-flag and pending-publication badges. Detail panel shows processing state, duplicate resolution, quarantine reason, plain-language quality flags and the 28 model features from the Feast online store. Find a record by source ID. Each open record has a shareable URL (`?tx=`). CSV export. | `/transactions` | `/transactions`, `/transactions/{id}`, `/transactions/{id}/features` |
| 6 | **Anomaly explorer**: merchant, period, type, what happened (plain-language headline), owner team, estimated impact in DZD, continuous score and criticality; filterable by type, criticality, merchant, category and period; most critical first; CSV export of all results | `/anomalies` | `/anomalies`, `/ops/overview` (period) |
| 7 | **Explanation page**: plain-language explanation, observed value vs the merchant's reference, ranked contributing factors, activity vs expected around the event, **hour-by-hour chart** of the day (by outcome, vs the merchant's typical day), and *How the engine decided* (Shapley breakdown, decision trace, normal ranges, expected-level formula) | `/anomalies/:id` | `/anomalies/{id}`, `/anomalies/{id}/explanation`, `/anomalies/{id}/xai`, `/ops/merchants/{id}`, `/ops/merchants/{id}/hours/{day}` |
| 8 | **Protected operator access**: sign-in screen and a route guard on every other screen. The token is verified against the backend before access is granted. A 401 from any request signs the operator out and explains why. Sign-out is in the sidebar. | `/login` | `/auth/me` |
| 9 | **Connected navigation and refresh**: each screen keeps **its own filters**. The sidebar and breadcrumbs reopen a screen exactly as you left it. Drill-down links (clicking a merchant, a bar, a channel, "Explore transactions", "Supporting transactions") carry the current context to the next screen. Filters live in the URL, so they survive reloads and can be shared. Breadcrumbs. A manual **Refresh** button and **auto-refresh** (off / 30 s / 1 min / 5 min, remembered). A **data freshness** badge (Live / Catching up / Stale / No data) whose tooltip shows the latest transaction, last processed, last published, worker heartbeat and when the screen was last updated. | header | `/data/status` |
| 10 | **Reliable interface states**: skeleton loaders. Empty states with guidance. Error states with Retry. An "unavailable" state for 503 or an unreachable backend. A stale-data banner that keeps the last good data when a refresh fails. Responsive layout (collapsible sidebar, phone-width layout). Keyboard-operable rows, sort headers and menus, ARIA labels, light/dark theme (press `d` or use the header button). | everywhere | — |
| 11 | **PDF report export**: from the overview, a dialog prefilled with the current filters lets you change them (several values per filter), choose sections, generate an A4 report in the console's style (KPIs vs previous period, highlights, daily trends, outcomes, channels, categories, merchants and watchlist, anomalies) and download it | `/` → *Export report* | `/reports/dashboard.pdf` |
| 12 | **Critical email alerts**: administrator accounts (name, email, alerts on/off, test email) and the log of recent alerts. Only **critical** anomaly episodes are emailed, each once, one summary email when several arrive together. See [docs/alerts.md](docs/alerts.md) | `/alerts` | `/alerts/*` |
| 13 | **Ask the dashboard** assistant (optional): read-only questions in English, French or Darija, from the header. The panel, like the transaction detail panel, is **resizable**: drag its left edge, use the arrow keys, double-click to reset; each panel remembers its width | header | `/assistant/*` |

Additional features:

- **Pipeline status page** (`/system`): backfill progress, change-capture connector, Kafka lag, replication slot, worker heartbeat, clean, duplicate, quarantined and pending counts, p95 processing latency, and the frozen feature schema with its category mapping (`/pipeline/status`, `/features/schema`).
- **Value case** (`/value-case`): yearly cost of no monitoring vs the AI engine (revenue lost, merchants lost, analyst time). Detection quality and incident volume are measured (`/ops/value-case`); the operator sets the business assumptions with sliders, and a sensitivity chart shows which assumption moves the savings most.
- **CSV export** of the merchant, anomaly and transaction tables.
- **Privacy and wording rules:** no card numbers (raw or masked) are ever requested or shown, and the interface uses operational wording only. The word "fraud" appears nowhere in the UI.

### Look and feel

- **Theme:** dark by default (near-black canvas, graphite cards). Data is shown in **green** and actions and alerts in deep **SATIM red**. A light theme is available from the header button (or press `d`), and the choice is remembered.
- **Typography:** Montserrat with tabular figures. The interface scales up on laptop and desktop screens: 17px base from 1280px wide (e.g. 15.6" laptops) and 18px from 1700px.
- **Card layout:** the overview reads top to bottom: verdict, the four indicators, what needs attention, then the activity chart. Details are one click away (triage queue → anomaly detail → merchant → transactions).
- **Motion:** staggered card entrance, numbers that count up, bars and meters that grow, charts that draw in, a soft glow that follows the cursor on cards, a live heartbeat line in the data-freshness badge, and an animated payment network behind the sign-in screen (green pulses are payments, red ones are rejections). All animations turn off automatically when the operating system's "reduce motion" setting is on.

### Operator screens powered by the AI engine

| Screen | What it shows |
| --- | --- |
| **Anomalies → detail** | Plain-language explanation, observed vs usual level, plus *How the engine decided*: exact Shapley breakdown of the score, decision trace (which rule fired), normal range of every indicator for that day, expected-level formula, day by day across the episode |
| **Triage queue** | Anomalies grouped into incidents (network-wide or merchant) and strictly ranked by priority (impact, urgency, confidence, breadth, actionability), with owner and first steps; replayable at any past date |
| **Network incidents** | Problems shared by many merchants at once: merchants flagged per day, **rejection map channel × day** (click a day), **channel × hour** map of the worst (or selected) day, **activity vs usual by category × day** (separates holidays from incidents), then each confirmed incident with impacted merchants and root-cause hypothesis |
| **Forecast** | Next 7 days per merchant or for the whole network, with an 80 % range, drivers (TreeSHAP) and look-ahead alerts. Updated by the insights worker after completed detection runs |
| **Merchant → Brief** | Printable one-page health brief: status, KPIs vs previous period, episodes with explanations, outlook, follow-up |

In explicit artifact mode, the console reads saved explanations and model-lab data from `backend/artifacts/insights/`. Regenerate them from saved scores with:

```bash
cd backend
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.export_insights
```

For artifact mode, export the hourly counts from the cleaned training and evaluation transactions:

```bash
cd backend
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.export_activity
```

A full engine run (command below) also writes the forecasts there. To (re)build only the forecasts from the stored scores, with the forecaster selected in `artifacts/model_selection.json` (currently Transformer + Timestral-209M), without touching the prediction file (about 3 minutes; Timestral needs its Hugging Face weights once):

```bash
cd backend
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.forecast_only
docker compose up -d --build --wait backend   # serve them
```

The Forecast page is written for operations staff: the expected activity for the next 7 days with a likely range, one card per day (compared with the same day last week), the busiest and quietest days, merchants to watch and, for a merchant, the main reasons behind its forecast in plain words. Model comparisons stay in the notebooks and `GET /model/lab`.

### Anomaly screens and the AI engine

The anomaly screens show completed merchant-day episodes from the **AI engine**. Each episode includes a criticality, an official anomaly type, a 0–1 score and a grounded explanation. The saved evaluation run contains 32 episodes and 82 flagged merchant-days. The engine is a statistical evidence engine with a deep-ensemble consensus (AutoEncoder, VAE, Transformer-AE, k-NN, MCD), selected in `backend/notebooks/` (held-out cross-validation F1 0.968 on 7 labelled training episodes). Details: [docs/models/MODEL_REPORT.md](docs/models/MODEL_REPORT.md) and [docs/models/TEST_METRICS.md](docs/models/TEST_METRICS.md).

The prediction file is **`backend/outputs/y_pred_anomalies.csv`** (711 rows, template order, 50 flagged). `GET /model` shows its SHA-256 in artifact mode.

Each detected incident also gets a predicted **anomaly type** with a confidence (7 / 7 labelled incidents typed correctly); the per-day types for the test period are in `backend/outputs/y_pred_anomaly_types.csv`. See [docs/models/ANOMALY_TYPES.md](docs/models/ANOMALY_TYPES.md).

The detection and insights services install the ML dependencies. To regenerate the offline evaluation artifacts:

```bash
cd backend
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.run
cd .. && docker compose up -d --build --wait backend
```

Other engine commands (from `backend/`, same `uv run --with-requirements requirements-ml.txt` prefix): `python -m technocraft_backend.ml.pipeline.evaluation` (model report), `python -m technocraft_backend.ml.pipeline.holdout` (held-out metrics), `pytest -q tests/ml` (engine guarantees, ~8 min). Re-execute the notebooks (~1.5 h) with `uv run --with-requirements notebooks/requirements.txt jupyter nbconvert --to notebook --execute --inplace --ExecutePreprocessor.timeout=3600 notebooks/0*.ipynb`.

### Critical email alerts

Create an administrator on the **Alerts** page (Platform section) or with
`docker compose exec backend uv run --frozen --no-dev --no-sync technocraft create-admin --name "Name" --email you@example.dz --test`.
The detection worker then emails administrators about new **critical** episodes. Locally every
email lands in **Mailpit** (http://127.0.0.1:8025). For real delivery set `SMTP_HOST`,
`SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USERNAME`, `SMTP_PASSWORD` and
`ALERT_SENDER=Name <address>` in `.env`, then `docker compose up -d backend detection`.
Details, rules and deliverability advice: [docs/alerts.md](docs/alerts.md).

### Replay transactions in the main dashboard

Start the regular console, then run:

```bash
python backend/scripts/simulate_stream.py --days 2 --min-delay 0.25 --max-delay 0.75
```

Open the printed link and sign in with the temporary token from the file named by the launcher. Replay starts when the isolated pipeline is ready. The normal dashboard shows payments as they are processed and provisional predictions at simulated hourly checkpoints and confirmed anomalies as each replay day closes. **Exit replay** returns to live monitoring. Ctrl+C in the launcher removes the isolated replay resources. See [Replay operations](docs/simulation.md).
## 3. Development

**Frontend** (hot reload, proxies `/api` to the backend on port 8000):

```bash
docker compose up -d --wait backend worker   # backend stack running
cd frontend && npm install && npm run dev     # http://localhost:5173
npm run lint && npm run build                 # checks
```

**Backend** (Python 3.12 + uv; run from `backend/`):

```bash
cd backend
uv sync --frozen
uv run pytest -q -m 'not e2e'
uv run ruff check src tests && uv run ruff format --check src tests
```

To run the API on the host instead of in Docker: `docker compose stop backend`, then from `backend/` run `uv run --env-file ../.env technocraft serve`. The CSVs are found in the root `data/` folder automatically; override with `TECHNOCRAFT_DATA_DIR`.

Database integration tests need `TEST_DATABASE_URL` pointing to a disposable PostgreSQL database named `technocraft_test*`. The opt-in end-to-end test needs `E2E_DATABASE_URL` pointing to a disposable `technocraft_e2e*` database. Both refuse other database names. See [validation](docs/validation.md) for details.

## 4. Configuration (`.env`)

### Merchant profiling

The **Merchant profiling** sidebar shows groups of merchants with similar daily
transaction patterns. Open a group to inspect its normalized prototype, compare
up to five members, browse snapshot KPIs and channel/category breakdowns, and
follow a member to its live merchant profile.

Profiles use the latest 30 calendar days of canonical transactions in
`Africa/Algiers`, across all data splits and channels. Their window is independent
of dashboard filters. Missing days have zero counts; undefined rates and averages
remain null. Counts, value, average amount, rejection rate, active days, daily
average/variability and seven-day growth update after ingestion commits. The latest
day is marked provisional when still in progress.

The separate `profiling` Compose service uses tslearn DTW k-means, with each
merchant's counts normalized independently. It selects 2–6 groups using DTW
silhouette scores, requires at least two members per group, and checks for changed
inputs every five minutes. Merchants need 30 days since their first recorded
transaction; inactive and constant series remain unclustered with an explanation.
Groups describe activity patterns and do not imply an anomaly classification.

Clustering waits for ingestion to catch up. Its PostgreSQL snapshots survive
restarts and group links stay on the selected run. A refresh failure preserves
the previous result and displays a delayed-refresh state. No CSV reimport or AI
engine run is needed. `docker compose up -d --build --wait` includes this service.

Host development (from `backend/`, after database setup):

```bash
uv sync --frozen --extra profiling
uv run --extra profiling --env-file ../.env technocraft profile-once
uv run --extra profiling --env-file ../.env technocraft profile-worker
uv run --extra profiling pytest -q tests/test_profiling.py
```

Database tests require the disposable `TEST_DATABASE_URL` described above. The API
and ingestion images use the lightweight `runtime` Docker target; only the
`profiling` target installs tslearn. Stop `profiling` to disable background fitting
without stopping transaction processing.

| Variable | Purpose |
| --- | --- |
| `API_TOKEN` | Operator/API credential (≥ 16 chars). Used to sign in to the console. |
| `POSTGRES_PASSWORD`, `POSTGRES_DB` | Local PostgreSQL credentials (applied when the volume is created) |
| `DOCKER_DATABASE_URL` | Connection used by all containers (`postgres:5432`) |
| `DATABASE_URL`, `SETUP_DATABASE_URL`, `CDC_DATABASE_URL`, `API_DATABASE_URL` | Host-side connections (`127.0.0.1:55432`) for running the backend outside Docker |
| `WEB_PORT`, `API_PORT`, `POSTGRES_PORT`, `KAFKA_PORT`, `CONNECT_PORT` | Host port overrides (defaults 8080, 8000, 55432, 59092, 18083) |
| `CORS_ORIGINS` | Only needed if a browser calls the API directly. The bundled console uses its `/api` proxy instead. |
| `PREPROCESSING_VERSION`, `KAFKA_*`, `DEBEZIUM_*` | Pipeline versioning and stream names (defaults are fine) |
| `PROFILING_INTERVAL_SECONDS` | Background clustering interval; default 300, allowed 30–3600 seconds |
| `DETECTION_RESULTS_SOURCE` | `database` (default, use operational results) or `artifacts` (serve the stored evaluation run) |
| `ALERTS_ENABLED`, `ALERT_LOOKBACK_DAYS` | Critical email alerts on/off (default on) and how recent an episode must be to be emailed (default 2 days) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `ALERT_SENDER`, `CONSOLE_URL` | Mail server for alerts (defaults deliver to Mailpit) and the console address used in email links |
| `ASSISTANT_ENABLED`, `GOOGLE_API_KEY`, `ASSISTANT_MODEL`, `ASSISTANT_DATABASE_URL`, `DOCKER_ASSISTANT_DATABASE_URL` | Optional dashboard assistant (see [docs/assistant.md](docs/assistant.md)) |

## 5. Backend API

`GET /healthz` is public. Every other endpoint needs `Authorization: Bearer <API_TOKEN>`.

| Endpoint | Result |
| --- | --- |
| `GET /auth/me` | Authenticated operator identity |
| `GET /dashboard/summary` · `/dashboard/trends` · `/dashboard/breakdown` | KPIs with period comparison · zero-filled daily/hourly series · grouped metrics |
| `GET /merchants`, `GET /merchants/{id}` | Merchant directory and detail |
| `GET /transactions`, `GET /transactions/{id}` | Clean transaction browsing, and source-ID resolution (duplicates and quarantine) |
| `GET /transactions/{id}/features` | Processing state, quality flags and Feast features |
| `GET /filters`, `GET /data/status` | Filter values, coverage, freshness |
| `GET /live/status` | Processing progress and version stamps used by the dashboard to refresh changed panels |
| `GET /anomalies`, `/anomalies/{id}`, `/anomalies/{id}/explanation` | AI-engine anomaly episodes and their grounded explanations |
| `GET /model` | Selected model and held-out reference metrics; no live submission file |
| `GET /detection/status`, `/transactions/{id}/detection` | Detection freshness and transaction inclusion in merchant-day inference |
| `GET /model/lab`, `GET /insights/status` | Model card, benchmark, validation, cleaning; what insights are available |
| `GET /anomalies/{id}/xai` | Engine explainability per day: Shapley breakdown, decision trace, normal ranges |
| `GET /triage?as_of=` | Ranked incident queue (replayable) |
| `GET /network/incidents` | Network-wide incidents and simultaneous anomalies per day |
| `GET /forecast?target=&merchant_id=` | 7-day forecast with 80 % range, drivers, backtest (503 until a full engine run) |
| `GET /merchants/{id}/brief` | One-page merchant health brief |
| `GET /ops/overview`, `/ops/merchants`, `/ops/merchants/{id}`, `/ops/root-cause`, `/ops/value-case` | Overview, merchant directory and detail, root-cause maps and value-case inputs computed from the engine's merchant-day scores |
| `GET /reports/dashboard.pdf` | Filtered PDF report (repeat a filter to match several values; `sections=` to choose sections) |
| `GET /alerts/status`, `POST /alerts/admins`, `PATCH`/`DELETE /alerts/admins/{id}`, `POST /alerts/admins/{id}/test` | Critical-alert settings, administrator accounts, recent alerts, test email |
| `GET /pipeline/status`, `GET /features/schema` | Pipeline health, feature schema |
| `GET /profiling/merchants/{id}` | Live 30-day merchant profile and latest snapshot membership |
| `GET /profiling/clusters`, `GET /profiling/clusters/{id}?run_id=…` | Group overview/freshness and immutable group drilldown |

Filters, metric definitions and conventions are in [the API guide](docs/backend-api.md). Architecture, recovery and the Decision Log are in [docs/](docs/).

## Deliverables

| Slot | Where |
| --- | --- |
| D1 Working web platform | This README, section 1 (`docker compose up -d --build --wait`) |
| D2 AI engine | `backend/src/technocraft_backend/ml/`, `backend/notebooks/`, [docs/models/](docs/models/) (model report, test metrics, decision log, anomaly types) |
| D3 Source code and predictions | This repository; `backend/outputs/y_pred_anomalies.csv` (711 rows, template order) |
| D4 Technical documentation | [docs/architecture.md](docs/architecture.md), [docs/models/ARCHITECTURE.md](docs/models/ARCHITECTURE.md), [docs/decision-log.md](docs/decision-log.md), [docs/technical/stack-and-decision-log.pdf](docs/technical/stack-and-decision-log.pdf) |
| D5 Business pack | [docs/business/](docs/business/) (B1 taxonomy and impact matrix, B2 users and decisions map, B3 value case, B4 explanation standard, B5 business justification of the extensions) |
| D6 Final demonstration | [docs/presentation/index.html](docs/presentation/index.html) (open in a browser; F fullscreen, N speaker notes) and the live console |

Feature status against the specification: [docs/FEATURE_AUDIT.md](docs/FEATURE_AUDIT.md).

The `detection` Compose service automatically evaluates completed merchant-days through
dedicated offline Feast views, using the existing anomaly model. It handles silent days
and late arrivals while freezing the original training reference. Detection freshness is
shown separately from ingestion freshness. See [the live detection guide](docs/LIVE_DETECTION.md)
for setup, `technocraft detect-once` / `detection-worker`, parity checks and artifact rollback.

## 6. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `Set POSTGRES_PASSWORD in .env` (or similar) on `up` | `.env` is missing or incomplete. Copy `.env.example` and fill it in. |
| Console says "Monitoring service unreachable" | Check `docker compose ps -a` and `docker compose logs backend`. |
| Badge stays **Catching up** / totals still growing | Normal during the first import. Watch `docker compose logs -f worker` or the Pipeline status page. |
| Sign-in says the token was not accepted | Use the exact `API_TOKEN` from `.env`. If you changed it, restart: `docker compose up -d --wait`. |
| Database password errors after editing `.env` | The volume keeps its original password. Restore it, or reset with `docker compose down -v` (**deletes all data**). |
| Port already in use | Set `WEB_PORT` / `API_PORT` / … in `.env`, or stop the other stack using it (`docker ps`). |
| `docker: unknown command: docker compose` | Use `docker-compose` instead (standalone Compose). |
| Build fails in the `detection` image at `apt-get` (`Unable to connect to deb.debian.org`) | The image already uses HTTPS and retries the download 5 times; if all attempts fail, the network is blocking the Debian mirror: run the build again later or on another network. |
| Test email fails or alerts land in spam | Check `SMTP_*` (Gmail needs an App Password and `ALERT_SENDER=Name <address>`); ask each admin to mark the first email as *Not spam*. See [docs/alerts.md](docs/alerts.md). |

---

# Payment Anomaly Intelligence: Data & Submission Guide

## 1. Files Provided at Kickoff

| File | Rows | Period & Contents |
| --- | --- | --- |
| `X_train_transactions.csv` | 24,582 | Transactions, `1 Sep – 24 Oct 2026` (`35` merchants) |
| `y_train_labels.csv` | 1,890 | Daily training labels: `merchant_id, date, is_anomaly, anomaly_type` |
| `X_test_transactions.csv` | 8,790 | Unlabelled test transactions, `25 Oct – 13 Nov 2026` (`20` days) |
| `y_pred_template.csv` | 711 | Unified test submission template (`merchant_id, date, is_anomaly, anomaly_score`) |

Each label describes a **merchant's activity on a calendar day**, not an individual transaction.

**Important:** `X_test_transactions.csv` is unlabelled and may include anomaly patterns, holiday effects, cross-merchant incidents, and newly onboarded merchants that never appear in `y_train_labels.csv`.

## 2. Unified Submission Format (At Code Freeze)

Your final deliverable combines your working platform with your unified test prediction CSV:

1. **Running Web Platform (`D1`–`D4`):** Frontend + backend + integrated AI model (+ any value-add extensions) with a `README` allowing the technical evaluation team to run everything locally without your assistance.
2. **Filled Prediction File (`y_pred_anomalies.csv`):** Copied from `y_pred_template.csv` and populated programmatically by your backend:
   - `merchant_id`, `date`: keep exact template rows (`711` rows) unchanged.
   - `is_anomaly`: `1` if your model flags that merchant-day, else `0`.
   - `anomaly_score`: continuous numeric score (higher = more anomalous; required for ranking evaluation).
3. **Business Pack (`D5`):** `B1`–`B4` + justification of any value-add extensions.

## 3. Rules

- **No hand-edited predictions or test hardcoding:** The IT evaluation team will re-run your backend pipeline on `X_test_transactions.csv` to verify it deterministically reproduces `y_pred_anomalies.csv` and your dashboard results.
- **Official data only:** Do not substitute self-generated datasets.
- **Operational anomalies, not fraud:** Never use "fraud" labels or wording anywhere in the platform.

For database upgrades, live refresh configuration and benchmarks, see the [performance guide](docs/performance.md).
