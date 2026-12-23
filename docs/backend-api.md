# Operator backend API

The optional conversational SQL assistant is documented in [assistant.md](assistant.md),
including its POST contract, restricted reader and Gemini configuration.

## Stack and data access

FastAPI owns HTTP routing and authentication; SQLModel maps existing private
pipeline tables and executes monitoring queries; Pydantic validates query models
and explicit response models. Routes delegate to a read-only analytics service.
The existing Debezium/Kafka worker and Feast adapters keep their native clients.
The operator console in `frontend/` consumes these endpoints through a same-origin `/api` proxy. Anomaly endpoints serve the stored results of the integrated AI engine; Beyond Detection extensions are not exposed.

Monitoring queries read only `pipeline.cleaned_transactions` for the configured
`PREPROCESSING_VERSION`, so exact duplicates are counted once and quarantined
records are excluded. Pending online publication does not hide an already cleaned
transaction from monitoring; freshness reports that publication is catching up.
Training labels supply calendar coverage and identities for inactive merchants,
but are never served as predictions, scores, criticalities, or explanations.

Legacy imports that omitted card identifiers are supported. Setup adds a missing
generated transaction-day column without adding card data. Such inputs carry the
`card_identifier_unavailable` quality flag and deduplicate by the available
operational fields. Card identifiers still participate in the internal fingerprint
when present, and never appear in product responses.

SQLModel mappings do not create or alter tables at application startup. Run the
existing setup/bootstrap process to install the schema and two monitoring indexes,
then fit, initialize Feast, and backfill as described in the
[developer guide](../dev.md#start-the-local-stack). Rerunning setup on an existing
installation adds the indexes without rewriting source records.

Every monitoring request uses one PostgreSQL read-only, repeatable-read transaction
so its totals, comparison, and page agree even while inserts are ingested. Queries
have a ten-second statement timeout. Database failures return a sanitized HTTP 503;
internal SQL, connection strings, and parameters are not included in responses.

## Local PostgreSQL configuration

The default deployment is `docker compose up -d --build --wait`. PostgreSQL runs
in the `postgres` service with logical replication enabled and stores data in the
persistent `postgres-data` volume. The `initialize` service creates the schema,
seeds the official training data once, initializes Feast, and registers Debezium.

Host-side uv commands use the four PostgreSQL URLs in `.env` pointing to
`127.0.0.1:55432/technocraft`. Compose overrides those with `DOCKER_DATABASE_URL`,
which uses `postgres:5432/technocraft`. All connection passwords match
`POSTGRES_PASSWORD`. Local connections use `sslmode=disable` and loopback/private
Docker networking. See the [developer guide](../dev.md#start-the-local-stack) for port overrides.

SQLModel preserves libpq connection options, uses a bounded pool of two connections
plus two overflow connections, and disables prepared statements for optional
transaction-pooling compatibility. The status/feature adapter has its own bounded
pool. No database or identity request is sent to a hosted provider.

The API is a network-wide SATIM operator backend. The local development services
use the configured PostgreSQL owner login. Bootstrap also creates scoped NOLOGIN
role groups `technocraft_runtime` and `technocraft_cdc` and applies RLS. Source/card
fields remain restricted; the monitoring ORM does not map card identifiers.

## Authentication

Every route below requires `Authorization: Bearer <API_TOKEN>`, except `/healthz`.
The private token is loaded from `.env` and compared in constant time. Missing,
incorrect, or malformed credentials return 401 with a Bearer challenge, before
monitoring database access. Supabase JWTs, API keys, and JWKS configuration are no
longer used. No external authentication service is required.

`GET /auth/me` returns `subject: "backend"`, `authentication: "backend_token"`, and
`role: "admin"`. Product endpoints remain read-only. Keep the shared token in
trusted local/server clients; a future browser authentication flow is outside this
backend migration. `CORS_ORIGINS` optionally allows exact browser origins.

## Merchant profiling contracts

Profiling uses its own network-wide 30-day window, ending on the latest canonical
transaction date in `Africa/Algiers`. Dashboard filter parameters do not apply.
It never reads anomaly targets. Every endpoint uses the standard Bearer token.

- `GET /profiling/merchants/{merchant_id}` returns a live `MerchantProfile`:
  window, first/last activity, daily series, normalized counts, KPIs, channel and
  category breakdowns, ingestion context, eligibility, and latest run membership.
  Missing calendar days have zero counts/value and null undefined averages/rates.
  No processed history returns 404. Monetary values are decimal strings.
- `GET /profiling/clusters` returns `state`, `run`, `clusters`,
  `unclustered_counts`, `input_changed`, `refresh_interval_seconds`,
  `worker_heartbeat_at`, and a sanitized
  `error_code`. States are `warming_up`, `current`, `catching_up`, `stale`, and
  `insufficient_data`. Before the first publication, `run` is null.
- `GET /profiling/clusters/{cluster_id}?run_id={id}` returns the specified run,
  group prototype, aggregate KPIs/breakdowns, and snapshot member profiles with
  DTW distances. Optional `q` searches merchant IDs; `limit` defaults to 20
  (1–100), `offset` to 0. Run IDs are required and version-scoped; an unknown
  run/group returns 404. Invalid parameters return 422.

Run metadata includes the source-data cutoff, date window, provisional latest-day
flag, algorithm configuration, candidate silhouette scores, chosen score, duration,
and merchant/group counts. Cluster IDs are meaningful only within their run.
Live profile KPIs can differ from saved membership KPIs after new arrivals.

`active_days` counts nonzero-count days; `average_daily_transactions` divides by
30; `daily_count_variability` is population standard deviation / mean daily count.
`seven_day_growth_percent` compares the last seven days with the preceding seven.
Undefined ratios remain null. Group rejection rates use pooled counts, not the
average of merchant rates. Centroids are normalized patterns, not payment totals.

## Filters and conventions

Shared query parameters:

| Parameter | Meaning |
| --- | --- |
| `merchant_id` | Exact merchant identifier |
| `start_date`, `end_date` | Inclusive local calendar dates, `YYYY-MM-DD` |
| `merchant_category` | Exact cleaned category value |
| `payment_channel` | Exact cleaned channel value |
| `transaction_status` | Exact cleaned status value |
| `source_split` | Optional `train`, `test`, or `live`; omitted means all splits |

Dates and chart buckets use **Africa/Algiers**. Without dates, the API selects the
last 30 days ending at the latest available dataset date, clipped to the beginning
of coverage. It does not default historical data to today's empty period. An
explicit future start date without an end selects that single empty day. Empty
databases return empty metrics and null coverage rather than fake sample data.
Requests support at most 366 days, or 31 days for hourly trends.

All monitoring results include a `context` containing version, timezone, effective
filters, dataset coverage, and freshness. Transaction detail and anomaly-unavailable
responses have their own smaller schemas. Pagination uses `limit` (1–200, default
50; breakdown default 100) and `offset` (default 0, maximum 1,000,000). Lists return
the matching total. Unknown query fields, invalid sort/group values, malformed
dates, inverted periods, and excessive page sizes return HTTP 422.

Amounts and averages are exact decimal **strings** in JSON. No currency is inferred
because the source dataset supplies no currency field. Negative, zero, and imputed
amounts follow the existing cleaning policy and remain included; transaction detail
exposes the corresponding quality flags. A rejection means status `Declined`
(case-insensitive for aggregation); `declined_rate` is declined count divided by
all matching transactions, expressed between 0 and 1. Other statuses appear in
status breakdowns. Empty-period averages and rates are null.

Percentage changes compare with the immediately preceding equal-length calendar
period, preserving every non-date filter. Changes use `(current - previous) /
abs(previous) * 100`; they are null when the previous value is zero or either value
is undefined. `previous_period` makes the comparison dates explicit.

## Endpoints

| Route | Result / additional query parameters |
| --- | --- |
| `GET /dashboard/summary` | Current/previous KPIs, previous period, percentage changes |
| `GET /dashboard/trends` | Zero-filled daily/hourly buckets; `granularity=daily\|hourly` |
| `GET /dashboard/breakdown` | Grouped KPIs; `group_by=merchant_id\|merchant_category\|payment_channel\|transaction_status`; limit/offset |
| `GET /reports/dashboard.pdf` | A4 PDF report in the console style (Montserrat, light theme; `Content-Disposition: attachment`). Same filters as the dashboard, but `merchant_id`, `merchant_category`, `payment_channel`, `transaction_status` and `source_split` may be repeated to match any of several values. Contents: scope, KPIs vs previous period, highlights, daily trends, outcomes, channels, categories, merchant top list and rejection watchlist, anomalies by criticality/type and top episodes. Repeat `sections=summary\|trends\|outcomes\|channels\|categories\|merchants\|anomalies` to choose sections (default: all). Every section, anomalies included, uses the resolved period; channel/status filters do not apply to merchant-day anomaly episodes |
| `GET /alerts/status` | Critical-alert settings (enabled, mail configured, sender, look-back days), administrator accounts and the 20 most recent alert deliveries |
| `POST /alerts/admins` | Create an administrator `{name, email, receives_alerts}`; 409 if the email exists (case-insensitive), 422 if invalid |
| `PATCH /alerts/admins/{id}` / `DELETE /alerts/admins/{id}` | Update (name, email, `receives_alerts`) or remove an administrator |
| `POST /alerts/admins/{id}/test` | Send a test email; 503 when SMTP is not configured, 502 when the mail server fails (no server output is returned) |
| `GET /merchants` | Merchant directory; literal substring `q`; `sort_by=merchant_id\|transaction_count\|total_amount\|last_transaction_at`; `order=asc\|desc`; limit/offset |
| `GET /merchants/{merchant_id}` | Merchant summary, previous-period comparison, channel/status breakdowns |
| `GET /transactions` | Canonical transactions; `sort_by=timestamp\|amount\|merchant_id\|transaction_id`; `order=asc\|desc`; limit/offset |
| `GET /transactions/{source_id}` | Source outcome, canonical ID, duplicate flag, quality flags, and canonical transaction if available |
| `GET /filters` | Distinct merchant/category/channel/status/split values matching the selected filters |
| `GET /data/status` | Effective filters, coverage, and data freshness |
| `GET /anomalies` | AI-engine anomaly episodes, highest score first; merchant/category/split/date/type/criticality filters and pagination. Each carries its predicted `anomaly_type`, `type_confidence`, `type_scores` (evidence share per type) and `type_runner_up` (mixed incidents) |
| `GET /anomalies/{id}` | One immutable run-scoped episode (`{run_uuid}:EP-0001`); 404 if unknown |
| `GET /anomalies/{id}/explanation` | Grounded EN/FR explanation of the episode's peak day; 404 if unknown |
| `GET /model` | Selected model and held-out reference metrics; `submission: null` in live database mode |
| `GET /live/status` | Authenticated polling state for payment processing, confirmed detection, the current intraday snapshot, supplemental insights, profiling and replay |
| `GET /live/events` | Authenticated event stream. Each data frame carries the latest version stamps and processing state. Periodic comments keep an idle connection open. |
| `GET /live/metrics` | Network-wide live payments per second, recent publication p95 in milliseconds and pending publications |
| `GET /ops/context` | Resolved operational filter period and detection coverage |
| `GET /ops/overview/summary` | Compact Overview with KPIs, activity, priorities and merchant health |
| `GET /ops/merchants.csv` | Full matching merchant directory as CSV. Accepts the directory's search and health filters. |
| `GET /detection/intraday` | Provisional merchant activity for the current Algiers or replay day, with observed counts, time-matched expectations, signal and freshness. Accepts the activity filters |
| `GET /detection/status` | Detection heartbeat, pending work, target/completed cutoff, run UUID and reference review count |
| `GET /transactions/{source_id}/detection` | Inclusion state and the completed merchant-day result, when evaluated |
| `GET /model/lab` | Model card bundle: detector importance, benchmark, evaluation, holdout, selection, cleaning report |
| `GET /insights/status` | When the insights were exported, from what, and which forecasts exist |
| `GET /anomalies/{id}/xai` | Per day of the episode: exact Shapley values of the 0–100 engine score (they add up to it), decision trace, normal ranges, expected-value breakdown, holiday counterfactual, detector evidence, TreeSHAP of the Isolation Forest when exported with `shap` |
| `GET /triage` | Incidents (network or merchant) ranked by `priority = 100 × (0.35 impact + 0.25 urgency + 0.20 confidence + 0.10 breadth + 0.10 actionability)`; `as_of=YYYY-MM-DD` replays the queue with data up to that day |
| `GET /network/incidents` | Network incidents (channel, hour window, rejection rates, member merchants) and merchants flagged per day |
| `GET /forecast` | `target=n_tx|amt_acc`, optional `merchant_id`: 4-week history, 7-day P10/P50/P90, TreeSHAP drivers, backtest, metrics, look-ahead alerts. HTTP 503 `insight_unavailable` until the first forecast publishes for that target |
| `GET /ops/overview` | `start_date`, `end_date`, `merchant_category` (default: evaluation period). Situation, KPIs vs previous equal-length period, network activity vs expected, merchants × days anomaly map, anomalies by type, rejection rate by channel, top-5 triage priorities. Engine results only |
| `GET /ops/root-cause` | `start_date`, `end_date`, optional `day`: rejection rate channel × day, activity vs usual category × day, channel × hour of the worst (or given) day, merchants flagged per day |
| `GET /ops/merchants` | `start_date`, `end_date`, `merchant_category`: health directory (health, status, sparkline, unusual days, latest problem) |
| `GET /ops/merchants/{id}` | `start_date`, `end_date`: KPIs, daily activity vs expected band, episodes (headline, owner, impact), hour × day payment counts. 404 for an unknown merchant |
| `GET /ops/merchants/{id}/hours/{day}` | Payments per hour of one merchant-day by outcome, with the merchant's typical day (last 28 normal days) |
| `GET /ops/value-case` | Measured inputs of the value calculator: incidents observed, impact per incident, detection recall/precision of the engine and of a 3-sigma rule |
| `GET /merchants/{id}/brief` | Last 28 days vs previous 28: KPIs, health, rating, episodes with grounded summaries, outlook, follow-up |

In database mode, the insight endpoints serve published detection and supplemental results
from PostgreSQL. Episode explanations, detailed XAI and root-cause queries resolve the
episode's run ID. Forecasts include their generation time and use the latest successful
publication for the requested target. Snapshot-scoped sections may return 503 while
their first result is pending. In explicit artifact mode, insight endpoints read the
stored evaluation run.

Summary KPIs are transaction count, total amount, average amount, active merchant
count, accepted count, declined count, and declined rate. Trends and breakdowns
use the same definitions. Use the shared `merchant_id` filter on chart endpoints
to populate a merchant's detail view. Ordering has a stable identifier tie-breaker.

The merchant directory includes known merchants with no matching activity in the
selected period. Label-only merchants remain visible when no category/channel/
status/split filter requires transaction evidence. Merchant list categories,
channels, and last transaction time describe matching activity in the selected
period; they are empty/null for inactive merchants. A new merchant appears as soon
as its cleaned transaction arrives. Merchant IDs are not a fixed training list.

Transaction browsing returns canonical rows only. Detail can resolve a duplicate
source ID to its canonical record. A quarantined source ID returns its safe reason
code and no transaction payload. Unknown/unprocessed IDs return 404. No route
returns raw or masked card numbers, fingerprints, database credentials, or raw
source rows.

Anomalies come from the integrated AI engine (`backend/src/technocraft_backend/ml/`),
read from the latest successful PostgreSQL detection run. Each item is an *episode*:
consecutive flagged days of one merchant, with
its period, `anomaly_type` in the official taxonomy (`DROP_VOLUME`, `SPIKE_AMOUNT`,
`SPIKE_DECLINED`, `INTERRUPTION`, `ATYPICAL_SURGE`), `score` from 0 to 1 (the engine's
0–100 peak score divided by 100), `criticality` (`medium`/`high`/`critical`), and the
optional `engine_signal` (the engine's finer code, e.g. `SURGE_VOLUME`, `DRIFT_DOWN`),
`days`, category, and split. `payment_channel` and `transaction_status` filters do not
apply to episodes and are ignored. Lists return `availability: "available"` and the
real total. Before the first successful run, lists return `availability: "not_configured"`
with `total: null`. Old episode URLs remain available after later runs. Detection uses
completed Algiers days, including zero-activity days; a transaction contributes to a daily
result and is not scored independently. See [LIVE_DETECTION.md](LIVE_DETECTION.md) for inclusion
states, fixed training reference and explicit `DETECTION_RESULTS_SOURCE=artifacts` rollback.

Explanations give the affected indicator, observed and reference values,
contributing factors with weights, English text (`explanation`) and optional French
text, recommended action with its owning team, estimated impact in DZD, the
explained day, the evidence level, and any network incident shared with other
merchants. The prediction file keeps the engine's 0–100 `anomaly_score`.

Ingestion freshness uses processing/publication timestamps and worker heartbeat rather than
the historical transaction date. A heartbeat older than 30 seconds is stale;
pending publication or unaccounted source rows indicate catching up. `/pipeline/status`
continues to expose infrastructure diagnostics separately.
Detection freshness is separate: `/detection/status` reports the detector heartbeat,
pending source revisions, latest successful run and completed calendar cutoff.

## Run and verify

Start the services and let the initial backfill finish as described in the
[developer guide](../dev.md#start-the-local-stack). To run the API on the host,
stop the container with `docker compose stop backend`, then run:

```bash
cd backend && uv run --env-file ../.env technocraft serve
```

For HTTP calls, pass a credential in the Authorization header. A useful smoke check
is `/auth/me`, `/data/status`, `/dashboard/summary`, `/dashboard/trends`, `/filters`,
`/merchants`, and `/transactions`, followed by a merchant and transaction detail.
Confirm that summary counts and amounts equal the transaction list and grouped
breakdown totals under identical filters. All metrics are computed on request;
newly committed cleaned rows appear without restarting the HTTP service.

Tests use the existing guarded disposable `technocraft_test*` database and actual
PostgreSQL JSONB/timezone/RLS behavior. They never reset the main local database.
Current local verification results are recorded in [validation.md](validation.md).
