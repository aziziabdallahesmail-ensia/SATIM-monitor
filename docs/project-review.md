# TechnoCraft project review

Written on 22 December 2026 for revision `7a60ed0`. The historical coverage check uses 21 December 2026 as the reference date.

**Start with prediction reliability and financial consistency.** A fresh installation can lack enough recent history to score live activity. The dashboard and model also calculate different accepted-payment totals from the same transactions.

## Recommended order of work

| Priority | Area | First outcome to verify |
| --- | --- | --- |
| 1 | Prediction reliability | Missing history is clearly identified and never mistaken for an outage. |
| 2 | Data consistency | Operators can reconcile payment totals and compare equivalent time windows. |
| 3 | Dashboard accuracy | Status, times and model names reflect the results being displayed. |
| 4 | Real-time performance | Refresh and detection costs stay manageable as history grows. |
| 5 | Operational tools | Alerts reach intended recipients and the assistant explains current results. |
| 6 | Production readiness | Automated checks, access controls and recovery procedures are in place. |

## 1. Prediction reliability

### Missing history on a fresh installation

The default import ends on 24 October 2026. The intraday scorer needs five comparable days from the previous eight occurrences of the same weekday. On 21 December, **none of those eight dates** fell within the bundled training data. A merchant with new payments can therefore remain unscored for weeks.

The daily model fills gaps with zero activity to detect interruptions. Extending the training data through 20 December produced **1,995 zero-activity merchant-days** across 35 merchants and 57 days. These rows alone cannot establish whether the network was being monitored.

- Record when live monitoring began and whether ingestion was complete for each period. Preserve genuine zero-activity days within monitored periods.
- Evaluate a fallback using older reliable weekdays or similar merchants. Display the baseline source, age and number of comparable days. Keep the insufficient-history state when evidence is weak.
- Test a fresh installation, a new merchant, a delayed feed and a genuine interruption separately.

See [initialization](../backend/src/technocraft_backend/cli.py), [intraday scoring](../backend/src/technocraft_backend/intraday.py) and [daily aggregation](../backend/src/technocraft_backend/ml/pipeline/features.py).

### Intraday signal quality

An exploratory check ran the scoring rules hourly from 01:00 through 23:00 Algiers time on 11–24 October 2026. The 490 merchant-days included 31 labeled anomalous and 459 labeled normal. Each checkpoint used payments observed before that hour and excluded known anomalous reference days.

| Checkpoint | Anomalous days flagged out of 31 | Normal days flagged out of 459 |
| --- | ---: | ---: |
| 10:00 | 8 | 8 |
| 14:00 | 12 | 10 |
| 18:00 | 15 | 9 |
| 23:00 | 20 | 8 |
| At least one hourly flag | 21 | 31 |
| Two consecutive hourly flags | 21 | 20 |

The last two rows count each merchant-day once. Requiring consecutive flags removed 11 normal-day alerts in this sample. The labels cover entire days and do not establish the exact onset time of an incident.

**These are training-data observations.** Validate persistence at the live one-minute cadence on independent data before changing thresholds. Measure detection delay, precision, recall and the share of merchants eligible for scoring. Evaluate amount spikes, cancellations and channel disruptions alongside the existing volume and rejection signals. Use these results to decide whether a dedicated partial-day model is warranted.

## 2. Data consistency

Both processing paths counted 22,823 accepted payments in the deduplicated training data. Their value totals differed.

| Processing path | Accepted value in DZD |
| --- | ---: |
| Dashboard preprocessing | 307,317,374.04 |
| Daily model preprocessing | 307,712,937.18 |
| **Absolute difference** | **395,563.14** |

The [dashboard pipeline](../backend/src/technocraft_backend/preprocessing.py) filled 44 missing accepted amounts with the training median and retained 33 negative amounts. The [model cleaner](../backend/src/technocraft_backend/ml/pipeline/cleaning.py) excluded missing amounts from value totals and used absolute values for negatives.

Define one reporting policy for the dashboard, reports and assistant. Preserve the model's training contract and label any model-specific adjustments. Add a reconciliation test covering missing, negative, zero and duplicated amounts.

The [transaction detail comparison](../backend/src/technocraft_backend/analytics.py) also compares today's partial count with a full-day average across 28 days. Compare the same elapsed hours in Algiers time so normal morning traffic does not appear unusually low.

## 3. Dashboard accuracy

| Finding | Recommended change |
| --- | --- |
| The [forecast page](../frontend/src/pages/forecast.tsx) names Transformer and Timestral. [Live forecasts](../backend/src/technocraft_backend/ml/extensions/forecast.py) use LightGBM. | Render the model names returned by the API. Show an explicit empty state for merchants without forecasts. |
| [Timestamp formatting](../frontend/src/lib/format.ts) uses the browser timezone even where the label says Algiers. | Set `Africa/Algiers` explicitly. Test a timestamp near midnight from browsers in different timezones. |
| The [overview](../frontend/src/pages/dashboard.tsx) can show “All quiet” alongside provisional warnings. | Show provisional signals and confirmed incidents together, each with its evaluation time. Distinguish pending results from zero incidents. |

Make throughput, ingestion delay, merchant health, historical anomaly patterns and baseline coverage visible from the overview. Compute these metrics in the backend.

## 4. Performance and reliability

These are risks identified in the code. Benchmark them under representative load before choosing an optimization.

| Area | Recommended change |
| --- | --- |
| [Dashboard queries](../backend/src/technocraft_backend/live_results.py) load historical results into pandas. | Apply date and merchant filters in PostgreSQL and aggregate before transferring rows. |
| [Detection inputs](../backend/src/technocraft_backend/detection_inputs.py) load all received transactions before the unchanged-run check. | Check eligible changes first, preserving late-arrival handling and reference integrity checks. |
| [Live refresh](../frontend/src/hooks/use-live-refresh.ts) polls every two seconds by default. | Measure request volume across concurrent tabs. Evaluate server-sent events with polling as a fallback. |
| [Ingestion](../backend/src/technocraft_backend/pipeline.py) issues multiple SQL statements per event. | Batch writes while preserving deduplication, restart recovery and offset guarantees. |
| [Feature snapshots](../backend/src/technocraft_backend/detection_features.py) copy historical data for each run. | Define retention and archival rules that preserve published explanations and historical links. |
| The [daily worker](../backend/src/technocraft_backend/detection_worker.py) has no model runtime limit. | Add a configurable timeout, record failures and retain the last successful results during retries. |

## 5. Operational tools and deployment

- **Alerts** — [Delivery tracking](../backend/src/technocraft_backend/alerts.py) marks an episode sent when any recipient succeeds. Track outcomes per recipient and retry temporary failures without resending successful deliveries.
- **Assistant** — Add approved read-only views for provisional signals and forecasts. Include evaluation time, freshness and coverage in answers.
- **Access** — Replace the shared administrator token with individual operator accounts, scoped roles and expiring sessions for shared deployments. Separate database credentials by service.
- **Monitoring** — Add worker readiness checks, structured logs and metrics for ingestion lag, publication latency, scoring duration and failed runs.
- **Database** — Review the duplicate indexes on `(version, transaction_day)` in [bootstrap.sql](../backend/db/bootstrap.sql). Introduce versioned migrations and test backup restoration.
- **Replay** — Update the [simulation guide](simulation.md). The [launcher](../backend/scripts/simulate_stream.py) starts automatically and uses the main dashboard. Exit replay returns to live monitoring. Ctrl+C in the launcher removes temporary resources.

## 6. Maintainability and testing

Split large modules along existing responsibilities. Start with report data collection and PDF rendering in `reports.py` (1,373 lines), then separate data access from calculations in `operations.py` (847), `insights.py` (785), `alerts.py` (623) and `analytics.py` (516).

- Replace generic API response dictionaries with typed schemas for the overview, forecasts and incident views.
- Add frontend tests for live refresh, stale data, empty forecasts, timezone boundaries and replay isolation. Run them in CI alongside backend checks.
- Redirect [ML test outputs](../backend/tests/ml/test_platform.py) to temporary directories. The review run rewrote six tracked files, including the prediction CSV. All six were restored and the working tree was verified clean.

## Verification scope

- The broader backend run reported **267 passed and 2 deselected** against disposable PostgreSQL. The timeout wrapper returned a nonzero exit after pytest printed its summary. The run excluded the legacy ML suite, end-to-end test and exact model parity test.
- A focused run covering the dashboard, ingestion, alerts, reports, insights and replay passed **88 tests**. These overlap with the broader suite.
- Ruff lint and formatting, frontend lint and production build, Compose configuration and Git whitespace checks passed. Vite warned about a 1.23 MB minified main JavaScript bundle.
- Full ML and end-to-end validation remain incomplete. The findings above are recommendations for future work.
