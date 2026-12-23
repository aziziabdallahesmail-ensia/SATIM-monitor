# Live detection pipeline

```mermaid
flowchart LR
    A[PostgreSQL source] --> B[Debezium / Kafka]
    B --> C[CDC ledger + detection receipt / revision]
    C --> D[Completed Algiers day + frozen training reference]
    D --> E[Existing model cleaner and daily aggregation]
    E --> F[Immutable offline Feast snapshot]
    F --> G[Feast historical retrieval]
    G --> H[Unchanged anomaly model in isolated process]
    H --> I[Atomic versioned results and explanations]
    I --> J[API and console]
```

The existing transaction feature service and its 28 operational features keep their original
semantics. Detection uses two offline-only views, `detection_day_v1` and
`detection_transaction_v1`. The first contains the model's complete daily input contract;
the second supplies cleaned transaction context for systemic incidents and explanations.
Both are backed by `feast_offline.detection_features_v1`, with typed projections from an
immutable JSON payload. The snapshot UUID forms part of every Feast entity key. Required
missing rows/values fail a run; legitimate missing amounts, tickets and holidays stay missing.
Card tokens are used privately to compute distinct-card counts, then removed before publishing.

## Starting and operating

Run `docker compose up -d --build --wait`. Initialization applies additive tables, RLS and
Feast definitions. The CPU-only `detection` image has locked ML dependencies; the API and
CDC worker do not install Torch. For host development, use `cd backend && uv sync --frozen
--extra detection`, then `uv run --no-sync technocraft detection-worker` with the usual environment.
`technocraft detect-once` performs one cycle. `technocraft feast-apply` registers both operational
and detection views after `technocraft setup` on an existing installation.

The worker polls every `DETECTION_INTERVAL_SECONDS` (default 60). It evaluates through the
previous Algiers calendar day, after `DETECTION_GRACE_SECONDS` (default 300) past midnight.
A calendar advance triggers a run even without transactions. New payments from an open day feed the separate intraday scorer described below. Merchant timelines contain
zero rows from onboarding through that cutoff, including the initial historical-to-current
gap. Partial current-day transactions wait for day close. Late arrivals after the training
cutoff trigger a new full-history run, preserving shared systemic context and episode continuity.
This is batch merchant-day inference, not independent transaction scoring.

The initial reference freezes the database's training source IDs, labels and checksum once
CDC catches up. Future live records dated inside that training period, and new records marked
`train`, require explicit reference review. They do not silently change training. Mutations to
original training inputs fail the reference integrity check. Reference promotion is deliberately
manual: review the data and create a new preprocessing/reference version. Labels are reference
inputs, never served as anomaly predictions. Official test CSVs are not imported into live sources.

Each run records the feature contract, source revision, reference checksum, code/dependency/
selection signature and cutoff. The child process uses the original cleaning, feature formulas,
models, seeds and threshold selection. Forecasting is disabled. Runtime execution never writes
the official prediction CSV or model-report artifacts. Full eligible history is refitted using
the existing training rules; this favors fidelity over incremental training efficiency.

## Intraday predictions

The `intraday` Compose service checks published, deduplicated live payments every minute.
It compares payments through the same Algiers clock minute on up to eight prior
dates. It first uses the previous eight occurrences of the same weekday. If fewer
than five qualify, it looks back up to 16 weeks for the same weekday. It then
tries the previous 28 closed days, matching Algerian workdays (Sunday–Thursday)
or weekends (Friday–Saturday). Both fallbacks require recent published live activity
for that merchant and at least five reference dates. The scorer skips known anomalies,
configured holidays and dates with incomplete ingestion or no network activity.
The console shows the reference source, date range and day count for scored warnings.
Volume drop, volume surge and rejection spike signals are provisional and can
change on the next check. An idle merchant can still be evaluated as time advances.

If the connector or feature worker falls behind, the dashboard shows an ingestion
delay and retains the last same-day prediction. The confirmed daily detector still
supplies episodes, forecasts, PDF anomaly figures and critical emails.

## Main dashboard

`database` is the default results source. PostgreSQL supplies the dashboard's actual
payment counts and values. Completed detection runs supply expected levels, health,
anomaly episodes, network incidents, and run-specific explanations. The console uses an authenticated `GET /live/events` stream when visible and refreshes
the affected panels when worker results change. If streaming fails, it polls
`GET /live/status` every two seconds. Date filters remain in effect.

The `insights` service publishes the latest seven-day quantile LightGBM forecasts
and business root-cause explanations. It uses completed database runs and publishes
each result independently. Forecasts show their generation time and can lag the
current detection run. Published results and explanation links are scoped to the
detection run that produced them.

## Recovery, API and rollback

A session advisory lock permits one supervisor per preprocessing version. The supervisor emits
heartbeats while a child runs and terminates it on shutdown or lease loss. Failed/interrupted
runs remain recorded and retry. Day results, episodes, actual-context explanation facts and
completion revision publish in one transaction. Arrivals during a run retain a newer pending
revision. Prior successful runs remain readable; episode URLs include their run UUID.

- `GET /detection/status`: worker health, target and completed cutoffs, pending work and reference reviews.
- `GET /detection/intraday`: the latest filtered provisional snapshot, with its evaluation time and ingestion state.
- `GET /transactions/{id}/detection`: optional same-day intraday context plus confirmed evaluation state. States include `pending`, `awaiting_day_close`, `evaluated`,
  `excluded_model_input`, `reference_update_required` or `evaluation_only`, plus merchant-day context.
- `/anomalies`, episode details/explanations and `/model` read the latest successful database run.
  Previous run-specific episode links remain valid. No result silently falls back to CSV.

Set `DETECTION_RESULTS_SOURCE=artifacts` and recreate the backend for explicit rollback to saved
evaluation artifacts. The worker can continue producing shadow results. In database mode an empty
installation reports detection unavailable until its first successful run.

## Validation

`uv run --no-sync pytest -q tests/test_detection.py` uses an isolated `technocraft_test*` database.
It checks exact training features and nulls through real Feast, calendar and late-arrival policies,
replay receipts, concurrent revisions, retry behavior, API publication and reference integrity.
The `detection` marked parity test compares the original CSV entry point with Feast inputs in two
fresh processes in the same locked environment: identical decisions/episodes and scores within
`1e-9`. Official evaluation fixtures stay in disposable offline storage. Existing integration
and opt-in CDC E2E tests remain required; set `TEST_DATABASE_URL` and `E2E_DATABASE_URL` to disposable
databases, never the application database.

See the [performance and rollout guide](performance.md) for worker settings and benchmark commands.
