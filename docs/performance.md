# Dashboard performance and rollout

## Application changes

The console uses the compact `GET /ops/overview/summary` response. It includes the selected period, KPIs, incident priorities, activity and merchant health. Anomalies resolves its period through `GET /ops/context`. The original Overview endpoint remains available for clients that need its anomaly map. The merchant directory accepts `q`, `status`, `limit` and `offset`. Its CSV export includes the full matching selection.

The feature worker writes canonical payments and their daily and hourly totals in one transaction. Published payments also feed a minute-level rollup for intraday comparisons. Duplicate deliveries and resumed publication preserve both totals. Bootstrap fills the rollup tables from existing records before attaching the triggers. Run initialization during a maintenance window on large databases because backfill temporarily blocks writes to canonical transactions. The feature-store reset clears the rollups.

The daily detector checks whether its cutoff, input receipts, model signature or source mutation revision requires another run. Inference still verifies the frozen reference and evaluates the same model. The previous successful run remains visible if a model times out. Retained input snapshots continue to appear in the System page's storage totals.

## Upgrade and recovery

1. Run the usual Compose initialization with the updated image before restarting readers and workers.
2. Run `docker compose run --rm initialize technocraft remove-duplicate-index` after initialization to remove the redundant index on upgraded databases. The command verifies the retained index and uses a concurrent drop. It can be rerun.
3. Use the switches in the following table to isolate regressions during rollout.

| Setting | Default | Behavior |
| --- | --- | --- |
| `USE_INCREMENTAL_AGGREGATES` | `true` | Read rollups for dashboard activity and intraday scores. Set to `false` to read canonical transactions directly. |
| `LIVE_EVENTS_ENABLED` | `true` | Enable authenticated server-sent events. Clients fall back to polling if streaming fails. |
| `DETECTION_FAST_PATH_ENABLED` | `true` | Skip the historical load when the closed-period inputs are unchanged. |
| `DETECTION_MODEL_TIMEOUT_SECONDS` | `900` | Maximum live model subprocess duration. |
| `DETECTION_TERMINATION_GRACE_SECONDS` | `10` | Time allowed for model termination before a forced stop. |
| `CDC_BATCH_SIZE` | `100` | Maximum messages in an initial worker batch. |
| `CDC_BATCH_TIMEOUT_MS` | `1000` | Maximum time Kafka waits to collect a batch. |

## API contract changes

All application and replay JSON endpoints declare Pydantic response models. Dynamic model diagnostics retain typed JSON values. Replay status exposes the published run configuration fields and omits the internal input path. PDF and CSV endpoints stream their respective file formats.

To refresh the checked-in TypeScript schemas, install the locked backend environment and run the following commands from `frontend/`.

```bash
npm ci --prefix tools/openapi
npm run api:generate
npm run api:check
```

The generator exports both schemas locally from the application factory. It uses a dedicated TypeScript version compatible with the OpenAPI generator.

## Load testing

Use a separate Compose project and a database named `technocraft_test_performance*`. Point `TEST_DATABASE_URL` and `API_TOKEN` at that stack. Let initialization import the training data before seeding the fixture. Then allow the CDC worker to finish the backfill before starting the timed run.

```bash
cd backend
uv run --no-sync python tests/performance/load_dashboard.py --seed 1000000
uv run --no-sync python tests/performance/load_dashboard.py --clients 20 --rate 20
```

The runner reports HTTP median, p95 and p99 latency, errors, and commit-to-publication p95. The default load test uses two minutes of warm-up and ten minutes of measurement. Use synthetic rows at all benchmark sizes. Record PostgreSQL execution plans, Kafka lag, CPU and memory alongside the output so comparisons use the same machine, dataset and workload.

The acceptance workload is one million stored payments, 20 active dashboards and 20 incoming payments per second. Target API p95 is 500 ms for the Overview summary, 400 ms for the transaction list and 100 ms for live status. Measure publication p95 against five seconds and browser update p95 against three seconds.


## Local verification results

A read-only smoke benchmark used one million canonical payments, 100 synthetic merchants, 365 days of activity and 20 concurrent clients. Each endpoint handled 40 requests in a local FastAPI test process backed by PostgreSQL 16. All measured responses returned HTTP 200.

| Endpoint | Earlier hourly-rollup iteration, p95 | Final read path, p95 | Target |
| --- | ---: | ---: | ---: |
| Overview summary | 12,210 ms | 104 ms | 500 ms |
| Filtered transaction list | 10,480 ms | 358 ms | 400 ms |
| Live status | 356 ms | 104 ms using the shared snapshot | 100 ms |

The earlier iteration preceded the daily rollup, ledger counters and shared reads. These measurements are an implementation comparison. The sustained ingest and browser-latency targets still need verification with Kafka, Debezium and the model workers active.

The production build's main entry went from about 1.23 MB to 161 KB minified. The React and chart chunks are reported separately. The entry size alone does not measure the dashboard's total initial transfer.

The browser smoke test uses a simulated event stream and covers automatic warning updates, Algiers timestamps and the empty forecast state. Build the frontend and run `uv run --no-sync python ../frontend/tests/browser_smoke.py` from `backend/`. Set `CHROMIUM_BINARY` if Chromium is outside the executable search path.
