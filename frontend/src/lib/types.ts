// TypeScript mirrors of backend/src/technocraft_backend/schemas.py.
// Amounts are exact decimal strings in JSON (Pydantic Decimal).

export type Dimension =
  "merchant_id" | "merchant_category" | "payment_channel" | "transaction_status"
export type Granularity = "daily" | "hourly"
export type SourceSplit = "train" | "test" | "live"
export type AnomalyType =
  | "DROP_VOLUME"
  | "SPIKE_AMOUNT"
  | "SPIKE_DECLINED"
  | "INTERRUPTION"
  | "ATYPICAL_SURGE"
export type Criticality = "low" | "medium" | "high" | "critical"
export type ReportSection =
  | "summary"
  | "trends"
  | "outcomes"
  | "channels"
  | "categories"
  | "merchants"
  | "anomalies"
/** Report filters: every non-date filter accepts several values (any of them matches). */
export interface ReportFilters {
  start_date: string | null
  end_date: string | null
  merchant_id: string[]
  merchant_category: string[]
  payment_channel: string[]
  transaction_status: string[]
  source_split: SourceSplit[]
}
export type FreshnessState = "current" | "stale" | "catching_up" | "empty"

export interface ActivityFilters {
  merchant_id?: string | null
  start_date?: string | null
  end_date?: string | null
  merchant_category?: string | null
  payment_channel?: string | null
  transaction_status?: string | null
  source_split?: SourceSplit | null
}

export interface Coverage {
  start_date: string | null
  end_date: string | null
}

export interface Freshness {
  latest_transaction_at: string | null
  last_processed_at: string | null
  last_published_at: string | null
  worker_heartbeat_at: string | null
  state: FreshnessState
  data_available: boolean
}

export interface Context {
  version: string
  timezone: string
  filters: ActivityFilters
  coverage: Coverage
  freshness: Freshness
}

export interface Metrics {
  transaction_count: number
  total_amount: string
  average_amount: string | null
  active_merchants: number
  accepted_count: number
  declined_count: number
  declined_rate: number | null
}

export interface Summary {
  context: Context
  current: Metrics
  previous: Metrics
  previous_period: Coverage
  change_percent: Record<keyof Metrics, number | null>
}

export interface TrendPoint extends Metrics {
  timestamp: string
}

export interface Trends {
  context: Context
  granularity: Granularity
  items: TrendPoint[]
}

export interface GroupMetrics extends Metrics {
  key: string
}

export interface Breakdown {
  context: Context
  group_by: Dimension
  total_groups: number
  items: GroupMetrics[]
}

export interface FilterOptions {
  context: Context
  merchant_ids: string[]
  merchant_categories: string[]
  payment_channels: string[]
  transaction_statuses: string[]
  source_splits: string[]
}

export interface Merchant extends Metrics {
  merchant_id: string
  merchant_categories: string[]
  payment_channels: string[]
  last_transaction_at: string | null
}

export interface Page<T> {
  context: Context
  total: number
  limit: number
  offset: number
  items: T[]
}

export type MerchantList = Page<Merchant>

export interface MerchantDetail {
  merchant: Merchant
  summary: Summary
  status_breakdown: GroupMetrics[]
  channel_breakdown: GroupMetrics[]
}

export interface Transaction {
  transaction_id: number
  merchant_id: string
  timestamp: string
  transaction_day: string
  amount: string
  payment_channel: string
  transaction_status: string
  merchant_category: string
  quality_flags: string[]
  source_split: SourceSplit
  processing_state: "pending" | "published"
}

export type TransactionList = Page<Transaction>

export type ContextLevel = "higher" | "lower" | "usual"

/** GET /transactions/{id}/context — computed by the backend. */
export interface TransactionContext {
  source_id: number
  merchant_id: string
  day: string
  baseline_start: string
  baseline_end: string
  baseline_days: number
  usual: Metrics
  same_day: Metrics
  usual_transactions_per_day: number | null
  amount_ratio: number | null
  amount_level: ContextLevel | null
  volume_ratio: number | null
  volume_level: ContextLevel | null
  rejection_rate_change: number | null
  rejection_level: ContextLevel | null
}

export interface TransactionDetail {
  version: string
  source_id: number
  canonical_id: number | null
  is_duplicate: boolean
  processing_state: string
  reason: string | null
  quality_flags: string[]
  transaction: Transaction | null
}

export interface TransactionFeatures {
  source_id: number
  canonical_id: number | null
  state: string
  reason: string | null
  quality_flags: string[]
  published_at: string | null
  version: string
  features: Record<string, number> | null
}

export interface Anomaly {
  id: string
  merchant_id: string
  period: Coverage
  anomaly_type: AnomalyType
  score: number
  criticality: Criticality
  /** Predicted over the whole incident: share of detector evidence per official type. */
  type_confidence?: number | null
  type_scores?: Partial<Record<AnomalyType, number>> | null
  /** Second type with a large share (mixed incident), if any. */
  type_runner_up?: AnomalyType | null
  run_id?: string | null
  cutoff?: string | null
  engine_signal?: string | null
  days?: number | null
  merchant_category?: string | null
  impact_dzd?: number | null
  owner?: string | null
  headline?: string | null
}

export interface DetectionStatus {
  mode: "database" | "artifacts"
  state: string
  pending: boolean
  worker_state: string | null
  error_code: string | null
  completed_through: string | null
  target_cutoff: string | null
  completed_at: string | null
  run_id: string | null
  training_cutoff: string | null
  reference_update_required: number
}

export interface IntradayAssessment {
  merchant_id: string
  merchant_category: string | null
  state: "scored" | "insufficient_history"
  signal: "DROP_VOLUME" | "SURGE_VOLUME" | "SPIKE_DECLINED" | null
  count: number
  declined: number
  reference_days: number
  expected_count: number | null
  expected_rejection_rate: number | null
}

export interface IntradayStatus {
  id?: string | null
  day?: string | null
  evaluated_through?: string | null
  state: "waiting" | "current" | "ingestion_delayed" | "stale" | "outside_period" | "disabled"
}

export interface IntradaySnapshot extends IntradayStatus {
  items: IntradayAssessment[]
}

export interface LiveStatus {
  ingestion: {
    received: number | null
    processed: string | null
    published: string | null
    ingestion_worker: string | null
    profiling: number | null
    insights: string | null
  }
  detection: Omit<DetectionStatus, "reference_update_required">
  intraday?: IntradayStatus
  replay: {
    phase: string
    cursor: number
    total: string
    current_day: string | null
  } | null
}

export interface TransactionDetection {
  state:
    | "pending"
    | "awaiting_day_close"
    | "evaluated"
    | "excluded_model_input"
    | "reference_update_required"
    | "evaluation_only"
  unit: "merchant_day"
  day: string | null
  run_id: string | null
  intraday?: IntradaySnapshot | null
  result: {
    score: number
    is_anomaly: boolean
    episode_id: string | null
    signal: string | null
  } | null
}

export interface AnomalyExplanation {
  affected_indicator: string
  observed_value: string
  reference_value: string
  contributing_factors: string[]
  explanation: string
}

export interface AnomalyList {
  availability: "not_configured" | "available" | string
  message: string
  total: number | null
  items: Anomaly[]
  limit: number
  offset: number
}

export interface Operator {
  subject: string
  authentication: "backend_token"
  role: "operator" | "admin"
}

export interface FeatureSchema {
  version: string
  checksum: string
  timezone: string
  features: { name: string; dtype: string }[]
  category_mapping: Record<string, Record<string, string>>
}

export interface PipelineStatus {
  version: string
  source_transactions: number
  ingested_labels: number
  source_labels: number
  cleaned_transactions: number
  pending_publications: number
  records: Record<string, number>
  events: Record<string, number>
  workers: {
    consumer_group: string
    version: string
    heartbeat_at: string
    state: string
    retry_count: number
    error_code: string | null
  }[]
  processing_p95_ms: number | null
  consumer_lag: {
    state: string
    total?: number
    partitions?: {
      topic: string
      partition: number
      committed_offset: number
      earliest_offset: number
      latest_offset: number
      lag: number
      retention_gap: boolean
    }[]
  }
  replication_slot: {
    state?: string
    active?: boolean
    wal_status?: string
    retained_wal_bytes?: number
  }
  connector: { state: string | null; tasks?: { id: number; state: string }[] }
  unprocessed_source_transactions: number
  backfill_state: "caught_up" | "catching_up"
}

// ---------------------------------------------------------------------------
// AI-engine insights (read-only; served from the engine's stored results)

export interface ShapleyContribution {
  detector: string
  label: string
  evidence: number
  contribution: number
}

export interface NormalRange {
  indicator: string
  observed: number
  expected: number
  normal_from: number | null
  normal_to: number | null
  inside: boolean
  rule: string
}

export interface DecisionStep {
  rule: string
  text: string
}

export interface IsolationForestFeature {
  feature: string
  label: string
  value: number
  push_to_atypical: number
}

export interface DayXai {
  why: string
  shapley: { base: number; score: number; contributions: ShapleyContribution[]; additivity_error: number }
  normal_ranges: NormalRange[]
  ranges_note: string
  expected_breakdown: {
    mode: string
    reference?: string
    transactions?: { level: number; weekday_factor: number; holiday_factor: number; expected: number; formula: string }
    value?: { level: number; expected: number; formula: string }
    rejection_rate?: { expected: number; formula: string }
    [key: string]: unknown
  }
  decision_trace: DecisionStep[]
  isolation_forest: { base_path_length: number; path_length: number; evidence: number; features: IsolationForestFeature[] } | null
  holiday_counterfactual: { expected_without: number; score_without: number; score_with: number; text: string } | null
  evidence: Record<string, number>
}

export interface AnomalyXaiDay {
  date: string
  engine_score: number
  engine_signal: string
  official_type: AnomalyType
  criticality: Criticality
  flag_reason: string | null
  xai: DayXai | null
}

export interface AnomalyXai {
  anomaly_id: string
  merchant_id: string
  peak_date: string
  thresholds: { open: number; extend: number; hybrid: number; cold_start_extra: number; open_evidence: number } | null
  shap_available: boolean
  days: AnomalyXaiDay[]
}

export type IncidentStatus = "Ongoing" | "Recovering" | "Resolved"

export interface TriageIncident {
  rank: number
  incident_id: string
  scope: "Network" | "Merchant"
  signal: string
  official_type: AnomalyType
  title: string
  merchants: string[]
  n_merchants: number
  start: string
  end: string
  days: number
  status: IncidentStatus
  days_since_end: number
  peak_score: number
  mean_evidence: number
  impact_dzd: number
  owner: string
  channel: string | null
  window: string | null
  root_cause: string | null
  first_steps: string[]
  anomaly_ids: string[]
  systemic: boolean
  category?: string
  priority_score: number
  priority_components: Record<"impact" | "urgency" | "confidence" | "breadth" | "actionability", number>
  root_cause_ai?: import("@/lib/ops-types").RootSummary | null
}

export interface TriageQueue {
  as_of: string
  first_date: string
  last_date: string
  weights: Record<string, number>
  formula: string
  status_counts: Partial<Record<IncidentStatus, number>>
  incidents: TriageIncident[]
}

export interface NetworkIncident {
  root_cause_ai?: import("@/lib/ops-types").RootSummary | null
  incident_id: string
  kind: string
  date: string
  channel: string
  category: string | null
  hour_start: number
  hour_end: number
  network_evidence: number
  scan_llr: number
  tx_in_window: number
  declined_in_window: number
  rate_in_window: number
  rate_outside_window: number
  baseline_rate: number
  merchants_impacted: number
  merchants_with_traffic: number
  members: { merchant_id: string; tx_in_window: number; declined_in_window: number; member_evidence: number; impacted: boolean }[]
  root_cause_hypothesis?: string
  hourly?: { declined: number[]; total: number[] }
  flagged_merchants: string[]
  anomaly_ids: string[]
}

export interface NetworkIncidents {
  incidents: NetworkIncident[]
  simultaneous: { date: string; merchants: number }[]
  holidays: Record<string, string>
  merchants_total: number
}

export interface BriefPeriod {
  transactions: number
  accepted: number
  value: number
  avg_ticket: number | null
  rejection_rate: number | null
  days: number
}

export interface MerchantBrief {
  merchant_id: string
  category: string
  start: string
  end: string
  rating: "Stable" | "Under watch" | "Action needed"
  health: number | null
  health_start: number | null
  current: BriefPeriod
  previous: BriefPeriod | null
  delta: Record<"transactions" | "accepted" | "value" | "avg_ticket" | "rejection_rate", number | null>
  episodes: {
    anomaly_id: string
    start: string
    end: string
    days: number
    official_type: AnomalyType
    engine_signal: string
    criticality: Criticality
    score: number
    impact_dzd: number
    summary: string | null
    network_incident: string | null
  }[]
  outlook: { start: string; end: string; p10: number; p50: number; p90: number; alerts: { date: string; alert: string }[] } | null
  follow_up: string[]
  daily: { date: string; transactions: number; expected: number | null; health: number | null; flagged: number }[]
}

export type ForecastTarget = "n_tx" | "amt_acc"

export interface ForecastDriver {
  feature: string
  label: string
  value: number | string | null
  phi: number
  effect_pct: number
}

export type ForecastMembers = Record<string, number | null>

export interface ForecastPoint {
  date: string
  p10: number
  p50: number
  p90: number
  alert?: string | null
  level?: number | null
  last_week?: number | null
  members?: ForecastMembers
  drivers?: ForecastDriver[] | null
}

export interface ForecastBacktestPoint {
  date: string
  origin: string
  h: number | null
  actual: number | null
  p10: number | null
  p50: number | null
  p90: number | null
  naive: number | null
  members: ForecastMembers
}

export interface ForecastHorizon {
  h: number
  wape_model: number | null
  wape_naive: number | null
  coverage80: number
  points: number
}

export interface ForecastCandidate {
  name: string
  rank: number
  selected: boolean
  family: string | null
  wape_test: number | null
  wape_train: number | null
  wape_unseen: number | null
  origin_std: number | null
  coverage80: number | null
  skill: number | null
}

export interface ForecastSelection {
  members: string[]
  rule: string | null
  selected_by: string | null
  attribution: string | null
  leaderboard: ForecastCandidate[]
}

export interface ForecastData {
  target: ForecastTarget
  target_label: string
  merchant_id: string | null
  origin: string | null
  generated_at?: string | null
  members: string[] | null
  metrics: Record<string, unknown> | null
  importance: { feature: string; label: string; mean_abs: number }[] | null
  history: { date: string; actual: number | null; flagged: number }[]
  forecast: ForecastPoint[]
  backtest: ForecastBacktestPoint[]
  horizon: ForecastHorizon[]
  selection: ForecastSelection | null
  scope_metrics: { wape_model: number | null; wape_naive: number | null; coverage80: number | null; points: number } | null
  alerts: { merchant_id: string; date: string; alert: string; p50: number | null; level: number | null }[]
}

export interface ModelCard {
  selected_model: string
  selected_by: string | null
  consensus_members: string[]
  held_out_test_metrics: Record<string, number>
  forecast_members: string[]
  flagged_days: number
  episodes: number
  submission: { file: string; rows: number; flagged: number; sha256: string } | null
}

export interface InsightsStatus {
  built_at: string | null
  source: string | null
  shap_available: boolean
  forecast_targets: string[]
  xai_available: boolean
  forecast: { available: boolean; targets: string[]; built_at: string | null }
}

/** An administrator who can receive critical-anomaly email alerts. */
export interface AdminAccount {
  id: string
  name: string
  email: string
  receives_alerts: boolean
  created_at: string
}

export interface AlertNotification {
  alert_key: string
  episode_id: string
  merchant_id: string
  start_date: string
  end_date: string
  anomaly_type: AnomalyType
  score: number
  state: "sent" | "failed"
  recipients: number
  attempts: number
  error: string | null
  sent_at: string | null
  updated_at: string
}

export interface AlertStatus {
  enabled: boolean
  mail_configured: boolean
  sender: string
  lookback_days: number
  rule: "critical"
  admins: AdminAccount[]
  recent: AlertNotification[]
}
