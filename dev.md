# SATIM Monitor Developer Guide

[Project showcase](README.md) · [Contributor guidelines](AGENTS.md)

## Start the local stack

Install Docker Engine with Compose v2. From the repository root, create `.env` on first setup.

```bash
test -f .env || cp .env.example .env
```

Set a private `API_TOKEN` of at least 16 characters and a `POSTGRES_PASSWORD`. Use the same database password in `DOCKER_DATABASE_URL`, `DATABASE_URL`, `SETUP_DATABASE_URL`, `CDC_DATABASE_URL`, and `API_DATABASE_URL`. URL-encode the password in the connection strings if it contains reserved characters. Keep `.env` private.

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # API_TOKEN
python3 -c "import secrets; print(secrets.token_hex(16))"       # POSTGRES_PASSWORD
docker compose up -d --build --wait
```

Open [the console](http://127.0.0.1:8080) and sign in with `API_TOKEN`. The one-shot `initialize` service sets up PostgreSQL, imports the official training CSVs on an empty database, fits preprocessing, configures Feast, and registers Debezium. A successful exit from that service is expected. The worker then publishes the initial snapshot in the background. When catch-up finishes on a fresh import, expect 24,582 source payments, 24,429 clean payments, 153 duplicates, and 1,890 labels.

| Service | Local address | Port override |
| --- | --- | --- |
| Web console | `http://127.0.0.1:8080` | `WEB_PORT` |
| Backend API | `http://127.0.0.1:8000`, also available through the console at `/api` | `API_PORT` |
| PostgreSQL | `127.0.0.1:55432`, database `technocraft`, user `postgres` | `POSTGRES_PORT` |
| Kafka | `127.0.0.1:59092` | `KAFKA_PORT` |
| Kafka Connect | `http://127.0.0.1:18083` | `CONNECT_PORT` |
| Mailpit | `http://127.0.0.1:8025` | `MAILPIT_PORT` |

```bash
docker compose ps -a
docker compose logs --tail=50 -f worker backend
docker compose stop
docker compose up -d --wait
docker compose up -d --build --wait frontend
docker compose exec backend uv run --frozen --no-dev technocraft status
```

PostgreSQL and Kafka use persistent Compose volumes. PostgreSQL applies `POSTGRES_PASSWORD` when it first creates the database volume. Changing `.env` later requires updating the database password as well.

## Repository and runtime

| Path | Responsibility |
| --- | --- |
| [frontend/](frontend/) | React, TypeScript, Vite, and shadcn/ui operator console. nginx serves the production build and proxies `/api`. |
| [backend/src/technocraft_backend/](backend/src/technocraft_backend/) | FastAPI, SQLModel, Pydantic, ingestion and feature publication. `ml/` contains detection, explanations, and forecasting. |
| [backend/db/](backend/db/) and [backend/tests/](backend/tests/) | PostgreSQL schema and rollups, pytest suites, and load benchmarks. |
| [backend/notebooks/](backend/notebooks/), [backend/artifacts/](backend/artifacts/), and [backend/outputs/](backend/outputs/) | Model experiments, saved evaluation artifacts, and submission predictions. |
| [data/](data/) | Official training, evaluation, and submission inputs. |
| [compose.yaml](compose.yaml) and [compose.simulation.yaml](compose.simulation.yaml) | Main stack and isolated replay services. |

PostgreSQL stores source payments. Debezium captures changes and sends them through Kafka. The feature worker cleans and deduplicates payments, updates dashboard rollups, and publishes the 28 transaction features to Feast. FastAPI computes dashboard metrics and exposes typed responses for the main and replay APIs. The console uses an authenticated event stream for live refresh and polls when streaming is unavailable.

The intraday worker checks published payments every minute in `Africa/Algiers`. It compares the elapsed day with matching historical windows and requires five comparable days per merchant. The daily detector evaluates closed merchant-days after the configured grace period and handles late arrivals. The insights worker publishes seven-day forecasts and root-cause explanations from completed detection runs. Detailed runtime behavior is in [the architecture guide](docs/architecture.md) and [the live detection guide](docs/LIVE_DETECTION.md).

## Develop and test

Use Python 3.12 and uv for the backend, and Node.js 22.20.0 and npm for the frontend.

From `backend/`:

```bash
uv sync --frozen
uv run pytest -q -m 'not e2e'
uv run ruff check src tests
uv run ruff format --check src tests
```

Database integration tests require `TEST_DATABASE_URL` for a disposable `technocraft_test*` database. For end-to-end tests, start the local stack, configure `E2E_DATABASE_URL` for a disposable `technocraft_e2e*` database, and run `uv run pytest -q -m e2e`. Test fixtures reset schemas. See [the validation guide](docs/validation.md) for setup.

To run the API on the host, stop the container with `docker compose stop backend` from the repository root. Then run `uv run --env-file ../.env technocraft serve` from `backend/`. The host API finds the root `data/` directory by default. Set `TECHNOCRAFT_DATA_DIR` to override it.

With the API running, use these commands from `frontend/`:

```bash
npm ci
npm run dev       # Vite at http://localhost:5173 with an /api proxy
npm run lint
npm test
npm run build
```

Set `VITE_PROXY_TARGET` if the API is on a different address. After changing a Pydantic response model, install the locked backend environment and run `npm ci --prefix tools/openapi`, `npm run api:generate`, and `npm run api:check` from `frontend/`. Commit the regenerated contracts in `frontend/src/lib/generated/`. See [the frontend guide](frontend/README.md), [API reference](docs/backend-api.md), and [performance guide](docs/performance.md) for endpoint conventions, Chromium smoke tests, and benchmarks.

## Replay a payment stream

Start the main console first. From the repository root, run:

```bash
python backend/scripts/simulate_stream.py --days 2 --min-delay 0.25 --max-delay 0.75
```

Open the URL printed by the launcher and use the temporary token from the indicated file. Replay starts automatically once the isolated pipeline is ready. The main console shows replayed payments, provisional intraday signals at simulated hourly checkpoints, and confirmed results as each replay day closes. **Exit replay** returns to live monitoring. Ctrl+C in the launcher removes the isolated containers, volumes, and temporary credentials.

## Configure and operate

[.env.example](.env.example) lists the local defaults. Compose uses `DOCKER_DATABASE_URL`. Host commands use the other database URLs. Set `CORS_ORIGINS` only when a browser calls the API directly. For database upgrades, duplicate-index removal, and rollout switches, see [the performance guide](docs/performance.md) and [database maintenance](docs/database-maintenance.md).

- **Detection source.** The default `DETECTION_RESULTS_SOURCE=database` serves operational results. Select `artifacts` explicitly to inspect the saved evaluation run for September 1 through November 13, 2026.
- **Critical alerts.** Create an administrator on the Alerts page or run `docker compose exec backend uv run --frozen --no-dev --no-sync technocraft create-admin --name "Name" --email you@example.dz --test`. Local mail goes to Mailpit. For real delivery, set `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `ALERT_SENDER`, and `CONSOLE_URL`, then recreate the API and detection services with `docker compose up -d backend detection`. See [alert rules and delivery setup](docs/alerts.md).
- **Dashboard assistant.** The optional read-only assistant is disabled by default. Its prototype uses Gemini and a restricted PostgreSQL reader. See [assistant configuration](docs/assistant.md).
- **Merchant profiling.** The separate `profiling` service groups merchants by normalized daily activity over the latest 30 calendar days using DTW k-means. Published memberships persist in PostgreSQL. It checks for changes every five minutes by default through `PROFILING_INTERVAL_SECONDS`. For host development, run `uv sync --frozen --extra profiling`, then `uv run --extra profiling --env-file ../.env technocraft profile-once` or `technocraft profile-worker` with the same prefix. Run its tests with `uv run --extra profiling pytest -q tests/test_profiling.py`. See [profiling contracts](docs/backend-api.md#merchant-profiling-contracts).

## Model evaluation and submission

Labels describe one merchant on one calendar day. The official data contains 24,582 training payments, 1,890 daily labels, 8,790 unlabelled evaluation payments, and a 711-row prediction template. Initialization loads the training payments and labels. Keep the official CSVs and submission row order intact, and regenerate predictions from the model without test hardcoding. Card identifiers must stay out of product responses and reports. See [the data and submission guide](docs/models/DATA_GUIDE.md).

Run these commands from `backend/`:

```bash
# Reproduce the offline evaluation artifacts and submission CSVs
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.run

# Regenerate individual offline views from existing outputs
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.export_insights
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.export_activity
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.forecast_only

# Reproduce the evaluation, holdout metrics, and ML test suite
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.evaluation
uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.holdout
uv run --with-requirements requirements-ml.txt pytest -q tests/ml
```

`forecast_only` uses the forecaster in `backend/artifacts/model_selection.json` and leaves the prediction file intact. Timestral requires its model weights on first use. Rebuild the backend from the repository root with `docker compose up -d --build --wait backend` to serve regenerated artifacts. To re-execute the numbered notebooks from `backend/`, run `uv run --with-requirements notebooks/requirements.txt jupyter nbconvert --to notebook --execute --inplace --ExecutePreprocessor.timeout=3600 notebooks/0*.ipynb`.

| Deliverable | Where to find it |
| --- | --- |
| D1 · Web platform | [Local setup](#start-the-local-stack) |
| D2 · AI engine | [Model report](docs/models/MODEL_REPORT.md), [test metrics](docs/models/TEST_METRICS.md), and [anomaly types](docs/models/ANOMALY_TYPES.md) |
| D3 · Source and predictions | [Anomaly predictions](backend/outputs/y_pred_anomalies.csv) and [predicted types](backend/outputs/y_pred_anomaly_types.csv) |
| D4 · Technical documentation | [Stack and decision log](docs/technical/stack-and-decision-log.pdf), [model architecture](docs/models/ARCHITECTURE.md), and [feature audit](docs/FEATURE_AUDIT.md) |
| D5 · Business pack | [Taxonomy, operator decisions, value case, explanation standard, and extensions](docs/business/) |
| D6 · Demonstration | [Presentation](docs/presentation/index.html) and [transaction replay](#replay-a-payment-stream) |

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Compose reports a missing setting | Copy `.env.example` to `.env` if needed and configure the required values. |
| Console is unreachable or stays on **Catching up** | Check `docker compose ps -a` and `docker compose logs --tail=50 backend worker`. Initial publication can take a few minutes. |
| Sign-in fails after a token change | Use the exact `API_TOKEN` from `.env` and run `docker compose up -d --wait` to apply the change. |
| PostgreSQL rejects a changed password | Restore the previous password to regain access or change the password inside PostgreSQL. For a disposable local stack only, `docker compose down -v` deletes all stored data and lets you initialize fresh volumes. |
| Port is already in use | Change the corresponding port override in `.env` or stop the conflicting service. |
| `docker compose` is unavailable | Check whether Compose is installed as `docker-compose` or, with the Docker Snap, `snap run docker.compose`. |
| Detection image fails to download Debian packages | Retry when the package mirror is reachable. The image already uses HTTPS and retries downloads. |
