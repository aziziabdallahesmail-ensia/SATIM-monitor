"""Validated public monitoring and insights responses."""

from datetime import date as CalendarDate
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, JsonValue

from .schemas import (
    AnomalyType,
    Context,
    Coverage,
    Criticality,
    DetectionStatus,
    IntradayStatus,
    ModelCard,
    Schema,
)


class OpsContext(Context):
    evaluated_through: CalendarDate | None = None
    test_period: Coverage | None = None
    train_period: Coverage | None = None


class OverviewDataTransactionScope(Schema):
    payment_channel: str | None
    transaction_status: str | None
    merchants: float


class OpsKpis(Schema):
    transactions: int
    accepted_value: float | None
    rejection_rate: float | None
    anomalous_days: int
    merchants_affected: int
    episodes: int


class OpsKpiSetComparison(Schema):
    available: bool
    start_date: CalendarDate
    end_date: CalendarDate
    data_start: CalendarDate | None


class OpsKpiSet(Schema):
    current: OpsKpis
    previous: OpsKpis | None
    change: dict[str, float | None]
    comparison: OpsKpiSetComparison | None = None


class OverviewDataSituation(Schema):
    level: Literal["calm", "watch", "incident"]
    headline: str
    details: list[str]


class OverviewDataDailyItem(Schema):
    date: CalendarDate
    actual: int | None
    expected: float | None
    low: float | None
    high: float | None
    flagged_merchants: int
    holiday: str | None


class MapCell(Schema):
    score: float | None
    flagged: int
    signal: str | None
    actual: float
    expected: float | None
    episode: str | None


class OverviewDataMapRowsItem(Schema):
    merchant_id: str
    category: str
    days: list[MapCell | None]


class OverviewDataMap(Schema):
    days: list[str]
    holidays: dict[str, str]
    rows: list[OverviewDataMapRowsItem]
    threshold_open: float
    threshold_extend: float


class OverviewDataByTypeItem(Schema):
    signal: str
    label: str
    owner: str | None
    days: int
    episodes: int


class OverviewDataChannelsItem(Schema):
    channel: str
    payments: int
    rejected: int
    rate: float | None


class OverviewDataPrioritiesItem(Schema):
    rank: int
    incident_id: str
    title: str
    scope: str
    status: str
    owner: str | None
    priority_score: float | None
    impact_dzd: float | None
    start: CalendarDate
    end: CalendarDate
    n_merchants: int
    anomaly_ids: list[str]
    official_type: str


class HourlyPaymentPoint(Schema):
    hour: int
    actual: int
    expected: float | None


class HourlyPaymentActivity(Schema):
    evaluated_through: AwareDatetime
    reference_days: int
    hours: list[HourlyPaymentPoint]


class OverviewSummary(Schema):
    context: OpsContext
    transaction_scope: OverviewDataTransactionScope | None
    kpis: OpsKpiSet
    situation: OverviewDataSituation
    daily: list[OverviewDataDailyItem]
    by_type: list[OverviewDataByTypeItem]
    priorities: list[OverviewDataPrioritiesItem]
    hourly: HourlyPaymentActivity | None = None
    merchant_health: (
        dict[Literal["Healthy", "Under watch", "Needs action", "Unknown"], int] | None
    ) = None


class OverviewData(OverviewSummary):
    map: OverviewDataMap
    channels: list[OverviewDataChannelsItem]


class RateCell(Schema):
    rate: float | None
    payments: int
    rejected: int


class RootCauseDataChannelDayItem(Schema):
    channel: str
    days: list[RateCell | None]


class RootCauseDataCategoryDayItemDaysItem(Schema):
    ratio: float | None
    actual: float
    usual: float | None


class RootCauseDataCategoryDayItem(Schema):
    category: str
    days: list[RootCauseDataCategoryDayItemDaysItem | None]


class RootCauseDataChannelHourItem(Schema):
    channel: str
    hours: list[RateCell | None]


class RootCauseDataFlaggedPerDayItem(Schema):
    date: CalendarDate
    merchants: float
    holiday: str | None


class RootCauseData(Schema):
    context: OpsContext
    days: list[str]
    holidays: dict[str, str]
    channel_day: list[RootCauseDataChannelDayItem]
    category_day: list[RootCauseDataCategoryDayItem]
    focus_day: CalendarDate
    worst_day: CalendarDate
    channel_hour: list[RootCauseDataChannelHourItem]
    flagged_per_day: list[RootCauseDataFlaggedPerDayItem]


HealthStatus = Literal["Healthy", "Under watch", "Needs action", "Unknown"]


class MerchantHealth(Schema):
    merchant_id: str
    category: str
    health: float | None
    min_health: float | None
    status: HealthStatus
    transactions: int
    accepted_value: float | None
    anomaly_days: int
    episodes: int
    last_flagged: CalendarDate | None
    worst_type: str | None
    worst_criticality: str | None
    spark: list[float | None]
    spark_flagged: list[float]


class MerchantDirectory(Schema):
    context: OpsContext
    days: list[str]
    counts: dict[Literal["Healthy", "Under watch", "Needs action"], float]
    items: list[MerchantHealth]


class MerchantOpsDailyItem(Schema):
    date: CalendarDate
    actual: float
    expected: float | None
    low: float | None
    high: float | None
    flagged: int
    score: float | None
    signal: str | None
    health: float | None
    episode: str | None
    holiday: str | None


class MerchantEpisode(Schema):
    anomaly_id: str
    start: CalendarDate
    end: CalendarDate
    days: int
    type: str | None
    owner: str | None
    criticality: str
    peak_score: float | None
    impact_dzd: float | None
    headline: str | None
    network_incident: str | None


class MerchantOpsHourDay(Schema):
    days: list[str]
    hours: list[list[float]]


class MerchantOps(Schema):
    context: OpsContext
    merchant_id: str
    category: str | None
    health: float | None
    status: HealthStatus
    kpis: OpsKpiSet
    daily: list[MerchantOpsDailyItem]
    episodes: list[MerchantEpisode]
    hour_day: MerchantOpsHourDay | None


class DayHoursHoursItem(Schema):
    hour: int
    accepted: int
    rejected: int
    other: float
    typical: float | None


class DayHours(Schema):
    merchant_id: str
    date: CalendarDate
    reference_days: int
    hours: list[DayHoursHoursItem]


class ValueCaseInputsPeriod(Schema):
    start_date: CalendarDate
    end_date: CalendarDate
    days: int


class ValueCaseInputsDetectionEngine(Schema):
    recall: float | None
    precision: float | None
    held_out_f1: float | None
    mean_detection_delay_days: float | None


class ValueCaseInputsDetectionThreeSigma(Schema):
    recall: float | None
    precision: float | None
    mean_detection_delay_days: float | None


class ValueCaseInputsDetection(Schema):
    engine: ValueCaseInputsDetectionEngine
    three_sigma: ValueCaseInputsDetectionThreeSigma
    measured_on: str


class ValueCaseInputs(Schema):
    period: ValueCaseInputsPeriod
    merchants: float
    episodes_observed: int
    episodes_per_year: float
    median_impact_dzd: float
    mean_impact_dzd: float
    mean_episode_days: float
    accepted_value_per_day: float
    detection: ValueCaseInputsDetection


RootFamily = Literal["activity", "amounts", "quality", "network", "calendar"]


class RootDriver(Schema):
    feature: str | None = None
    label: str
    family: RootFamily
    display: str
    phi: float


class RootVerdict(Schema):
    family: RootFamily
    label: str
    share: float
    confidence: Literal["High", "Medium", "Low"]
    shares: dict[RootFamily, float]


class RootRecommendation(Schema):
    action: str
    owner: str
    because: str


class RootExplanation(Schema):
    base: float
    score: float
    surrogate: float | None = None
    drivers: list[RootDriver]
    verdict: RootVerdict
    recommendations: list[RootRecommendation]
    date: CalendarDate | None = None
    peak_date: CalendarDate | None = None
    days: int | None = None


class AnomalyRootCauseDaysValue(RootExplanation):
    flagged: int
    merchant_id: str
    episode_id: str | None = None
    incident_id: str | None = None


class RootSummary(Schema):
    verdict: RootVerdict
    drivers: list[RootDriver]
    recommendations: list[RootRecommendation]


class AnomalyRootCauseModelFidelity(Schema):
    r2: float
    mae_points: float
    mae_points_unusual_days: float | None = None
    flag_agreement: float
    protocol: str


class RootFeature(Schema):
    label: str
    family: RootFamily


class AnomalyRootCauseModel(Schema):
    type: str
    families: dict[RootFamily, str]
    fidelity: AnomalyRootCauseModelFidelity
    features: dict[str, RootFeature] | None = None
    watch_threshold: float | None = None


class AnomalyRootCause(Schema):
    anomaly_id: str
    merchant_id: str
    episode: RootExplanation
    days: dict[str, AnomalyRootCauseDaysValue]
    incident: RootSummary | None
    incident_id: str | None
    model: AnomalyRootCauseModel
    importance: list[dict[str, JsonValue]]


class AnomalyXaiThresholds(Schema):
    open: float
    extend: float
    hybrid: float
    cold_start_extra: float
    open_evidence: float


class ShapleyContribution(Schema):
    detector: str
    label: str
    evidence: float
    contribution: float


class DayXaiShapley(Schema):
    base: float
    score: float
    contributions: list[ShapleyContribution]
    additivity_error: float


class NormalRange(Schema):
    indicator: str
    observed: float
    expected: float
    normal_from: float | None
    normal_to: float | None
    inside: bool
    rule: str


class DayXaiExpectedBreakdownTransactions(Schema):
    level: float
    weekday_factor: float
    holiday_factor: float
    expected: float
    formula: str


class DayXaiExpectedBreakdownValue(Schema):
    level: float
    expected: float
    formula: str


class DayXaiExpectedBreakdownRejectionRate(Schema):
    expected: float
    formula: str


class DayXaiExpectedBreakdown(Schema):
    mode: str
    reference: str | None = None
    transactions: DayXaiExpectedBreakdownTransactions | None = None
    value: DayXaiExpectedBreakdownValue | None = None
    rejection_rate: DayXaiExpectedBreakdownRejectionRate | None = None


class DecisionStep(Schema):
    rule: str
    text: str


class IsolationForestFeature(Schema):
    feature: str
    label: str
    value: float
    push_to_atypical: float


class DayXaiIsolationForest(Schema):
    base_path_length: float
    path_length: float
    evidence: float
    features: list[IsolationForestFeature]


class DayXaiHolidayCounterfactual(Schema):
    expected_without: float
    score_without: float
    score_with: float
    text: str


class DayXai(Schema):
    why: str
    shapley: DayXaiShapley
    normal_ranges: list[NormalRange]
    ranges_note: str
    expected_breakdown: DayXaiExpectedBreakdown
    decision_trace: list[DecisionStep]
    isolation_forest: DayXaiIsolationForest | None
    holiday_counterfactual: DayXaiHolidayCounterfactual | None
    evidence: dict[str, float]


class ScoreOnlyXai(Schema):
    """Older runs may have stored only the score for a day."""

    model_config = ConfigDict(extra="forbid")
    score: float


class AnomalyXaiDay(Schema):
    date: CalendarDate
    engine_score: float
    engine_signal: str
    official_type: AnomalyType
    criticality: Criticality
    flag_reason: str | None
    xai: DayXai | ScoreOnlyXai | None


class AnomalyXai(Schema):
    anomaly_id: str
    merchant_id: str
    peak_date: CalendarDate
    thresholds: AnomalyXaiThresholds | None
    shap_available: bool
    days: list[AnomalyXaiDay]


IncidentStatus = Literal["Ongoing", "Recovering", "Resolved"]


class TriageIncident(Schema):
    rank: int
    incident_id: str
    scope: Literal["Network", "Merchant"]
    signal: str
    official_type: AnomalyType
    title: str
    merchants: list[str]
    n_merchants: int
    start: CalendarDate
    end: CalendarDate
    days: int
    status: IncidentStatus
    days_since_end: int
    peak_score: float
    mean_evidence: float
    impact_dzd: float
    owner: str
    channel: str | None
    window: str | None
    root_cause: str | None
    first_steps: list[str]
    anomaly_ids: list[str]
    episodes: list[str]
    systemic: bool
    category: str | None = None
    priority_score: float
    priority_components: dict[
        Literal["impact", "urgency", "confidence", "breadth", "actionability"], float
    ]
    root_cause_ai: RootSummary | None = None


class TriageQueue(Schema):
    as_of: CalendarDate
    first_date: CalendarDate
    last_date: CalendarDate
    weights: dict[str, float]
    formula: str
    status_counts: dict[IncidentStatus, float]
    incidents: list[TriageIncident]


class NetworkIncidentMembersItem(Schema):
    merchant_id: str
    tx_in_window: int
    declined_in_window: int
    member_evidence: float
    impacted: bool


class NetworkIncidentHourly(Schema):
    declined: list[float]
    total: list[int]


class NetworkIncident(Schema):
    root_cause_ai: RootSummary | None = None
    incident_id: str
    kind: str
    date: CalendarDate
    channel: str
    category: str | None
    hour_start: int
    hour_end: int
    network_evidence: float
    scan_llr: float
    tx_in_window: int
    declined_in_window: int
    rate_in_window: float
    rate_outside_window: float
    baseline_rate: float
    merchants_impacted: int
    merchants_with_traffic: int
    members: list[NetworkIncidentMembersItem]
    root_cause_hypothesis: str | None = None
    hourly: NetworkIncidentHourly | None = None
    flagged_merchants: list[str]
    anomaly_ids: list[str]


class NetworkIncidentsSimultaneousItem(Schema):
    date: CalendarDate
    merchants: float


class NetworkIncidents(Schema):
    incidents: list[NetworkIncident]
    simultaneous: list[NetworkIncidentsSimultaneousItem]
    holidays: dict[str, str]
    merchants_total: int


class BriefPeriod(Schema):
    transactions: int
    accepted: int
    value: float
    avg_ticket: float | None
    rejection_rate: float | None
    days: int


class MerchantBriefEpisodesItem(Schema):
    anomaly_id: str
    start: CalendarDate
    end: CalendarDate
    days: int
    official_type: AnomalyType
    engine_signal: str
    criticality: Criticality
    score: float
    impact_dzd: float
    summary: str | None
    network_incident: str | None


class MerchantBriefOutlookAlertsItem(Schema):
    date: CalendarDate
    alert: str


class MerchantBriefOutlook(Schema):
    start: CalendarDate
    end: CalendarDate
    p10: float
    p50: float
    p90: float
    alerts: list[MerchantBriefOutlookAlertsItem]


class MerchantBriefDailyItem(Schema):
    date: CalendarDate
    transactions: int
    expected: float | None
    health: float | None
    flagged: int


class MerchantBrief(Schema):
    merchant_id: str
    category: str
    start: CalendarDate
    end: CalendarDate
    rating: Literal["Stable", "Under watch", "Action needed"]
    health: float | None
    health_start: float | None
    current: BriefPeriod
    previous: BriefPeriod | None
    delta: dict[
        Literal["transactions", "accepted", "value", "avg_ticket", "rejection_rate"], float | None
    ]
    episodes: list[MerchantBriefEpisodesItem]
    outlook: MerchantBriefOutlook | None
    follow_up: list[str]
    daily: list[MerchantBriefDailyItem]


ForecastTarget = Literal["n_tx", "amt_acc"]


class ForecastDataImportanceItem(Schema):
    feature: str
    label: str
    mean_abs: float


class ForecastDataHistoryItem(Schema):
    date: CalendarDate
    actual: float | None
    flagged: int


ForecastMembers = dict[str, float | None]


class ForecastDriver(Schema):
    feature: str
    label: str
    value: float | str | None
    phi: float
    effect_pct: float


class ForecastPoint(Schema):
    date: CalendarDate
    p10: float
    p50: float
    p90: float
    alert: str | None = None
    level: float | None = None
    last_week: float | None = None
    members: ForecastMembers | None = None
    drivers: list[ForecastDriver] | None = None


class ForecastBacktestPoint(Schema):
    date: CalendarDate
    origin: CalendarDate
    h: float | None
    actual: float | None
    p10: float | None
    p50: float | None
    p90: float | None
    naive: float | None
    members: ForecastMembers


class ForecastHorizon(Schema):
    h: float
    wape_model: float | None
    wape_naive: float | None
    coverage80: float
    points: int


class ForecastCandidate(Schema):
    name: str
    rank: int
    selected: bool
    family: str | None
    wape_test: float | None
    wape_train: float | None
    wape_unseen: float | None
    origin_std: float | None
    coverage80: float | None
    skill: float | None


class ForecastSelection(Schema):
    members: list[str]
    rule: str | None
    selected_by: str | None
    attribution: str | None
    leaderboard: list[ForecastCandidate]


class ForecastDataScopeMetrics(Schema):
    wape_model: float | None
    wape_naive: float | None
    coverage80: float | None
    points: int


class ForecastDataAlertsItem(Schema):
    merchant_id: str
    date: CalendarDate
    alert: str
    p50: float | None
    level: float | None


class ForecastData(Schema):
    target: ForecastTarget
    target_label: str
    merchant_id: str | None
    origin: CalendarDate | None
    generated_at: datetime | None = None
    members: list[str] | None
    metrics: dict[str, JsonValue] | None
    importance: list[ForecastDataImportanceItem] | None
    history: list[ForecastDataHistoryItem]
    forecast: list[ForecastPoint]
    stale: bool = False
    backtest: list[ForecastBacktestPoint]
    horizon: list[ForecastHorizon]
    selection: ForecastSelection | None
    scope_metrics: ForecastDataScopeMetrics | None
    alerts: list[ForecastDataAlertsItem]


class InsightsStatusForecast(Schema):
    available: bool
    targets: list[str]
    built_at: datetime | None


class InsightsStatus(Schema):
    built_at: datetime | None
    source: str | None
    shap_available: bool
    forecast_targets: list[str]
    xai_available: bool
    forecast: InsightsStatusForecast | None = None


class FeatureSchemaFeaturesItem(Schema):
    name: str
    dtype: str


class FeatureSchema(Schema):
    version: str
    checksum: str
    timezone: str
    features: list[FeatureSchemaFeaturesItem]
    category_mapping: dict[str, dict[str, str]]


class PipelineStatusWorkersItem(Schema):
    consumer_group: str
    version: str
    heartbeat_at: AwareDatetime
    state: str
    retry_count: int
    error_code: str | None


class PipelineStatusConsumerLagPartitionsItem(Schema):
    topic: str
    partition: int
    committed_offset: int
    earliest_offset: int
    latest_offset: int
    lag: int
    retention_gap: bool


class PipelineStatusConsumerLag(Schema):
    state: str
    total: int | None = None
    partitions: list[PipelineStatusConsumerLagPartitionsItem] | None = None


class PipelineStatusReplicationSlot(Schema):
    state: str | None = None
    active: bool | None = None
    wal_status: str | None = None
    retained_wal_bytes: int | None = None


class PipelineStatusConnectorTasksItem(Schema):
    id: int
    state: str


class PipelineStatusConnector(Schema):
    state: str | None
    tasks: list[PipelineStatusConnectorTasksItem] | None = None


class PipelineStatus(Schema):
    version: str
    source_transactions: int
    ingested_labels: int
    source_labels: int
    cleaned_transactions: int
    pending_publications: int
    records: dict[str, float]
    events: dict[str, float]
    workers: list[PipelineStatusWorkersItem]
    processing_p95_ms: float | None
    last_detection_seconds: float | None = None
    stored_bytes: dict[str, int] | None = None
    consumer_lag: PipelineStatusConsumerLag
    replication_slot: PipelineStatusReplicationSlot
    connector: PipelineStatusConnector
    unprocessed_source_transactions: int
    backfill_state: Literal["caught_up", "catching_up"]


class TransactionFeatures(Schema):
    source_id: int
    canonical_id: int | None
    state: str
    reason: str | None
    quality_flags: list[str]
    published_at: AwareDatetime | None
    version: str
    features: dict[str, int | float | AwareDatetime | None] | None


class AdminAccount(Schema):
    id: UUID
    name: str
    email: str
    receives_alerts: bool
    created_at: AwareDatetime


class AlertNotification(Schema):
    alert_key: str
    episode_id: str
    merchant_id: str
    start_date: CalendarDate
    end_date: CalendarDate
    anomaly_type: AnomalyType
    score: float
    state: Literal["sent", "failed"]
    recipients: int
    attempts: int
    error: str | None
    sent_at: AwareDatetime | None
    updated_at: AwareDatetime


class AlertStatus(Schema):
    enabled: bool
    mail_configured: bool
    sender: str
    lookback_days: float
    rule: Literal["critical"]
    admins: list[AdminAccount]
    recent: list[AlertNotification]


class HealthResponse(Schema):
    status: Literal["ok"]


class TestEmailResponse(Schema):
    sent: bool
    email: str


class ModelLabResponse(Schema):
    lab: dict[str, JsonValue] | None
    evaluation: dict[str, JsonValue] | None
    holdout: dict[str, JsonValue] | None
    selection: dict[str, JsonValue] | None
    cleaning: list[dict[str, JsonValue]] | None
    insights: InsightsStatus
    card: ModelCard


class ReplayInfo(Schema):
    enabled: bool
    run_id: str


class ReplayControl(Schema):
    requested: str


class ReplayConfig(Schema):
    total: int
    first_day: CalendarDate
    last_day: CalendarDate | None = None
    days: int | None = None
    checksum: str | None = None
    seed: int | None = None
    min_delay: float | None = None
    max_delay: float | None = None
    initial_timeout: int | None = None
    barrier_timeout: int | None = None
    model_timeout: int | None = None


class ReplayCounts(Schema):
    inserted: int
    awaiting_cdc: int
    duplicates: int
    quarantined: int
    published: int
    pending_publication: int
    publication_p95_ms: float | None


class ReplayStatus(Schema):
    id: str
    phase: str
    requested: str
    config: ReplayConfig
    cursor: int
    event_time: datetime | None
    current_day: CalendarDate | None
    target_cutoff: CalendarDate | None
    completed_through: CalendarDate | None
    model_run_id: UUID | None
    heartbeat_at: AwareDatetime
    error_code: str | None
    started_at: AwareDatetime | None
    finished_at: AwareDatetime | None
    heartbeat_age_seconds: float
    counts: ReplayCounts
    unit: Literal["merchant_day"]
    timezone: Literal["Africa/Algiers"]


class ReplayRunSummary(Schema):
    cutoff: CalendarDate
    state: str
    id: UUID
    created_at: AwareDatetime
    completed_at: AwareDatetime | None
    error_code: str | None
    duration_seconds: float


class ReplayDayActivity(Schema):
    day: CalendarDate
    transactions: int
    merchants: int


class ReplayMerchantActivity(Schema):
    merchant_id: str
    transactions: int
    latest_transaction_at: datetime | None


class ReplayMetrics(Schema):
    transactions: int
    accepted_value: float
    rejection_rate: float | None
    excluded: int
    merchant_days: int
    affected_merchants: int


class ReplayOverview(Schema):
    days: list[ReplayRunSummary]
    activity: list[ReplayDayActivity]
    merchants: list[ReplayMerchantActivity]
    metrics: ReplayMetrics


class ReplayPrediction(Schema):
    anomaly_score: float | None
    is_anomaly: int | None
    episode_id: str | None
    signal: str | None


class ReplayTransaction(Schema):
    csv_row: int
    source_id: int
    committed_at: AwareDatetime
    merchant_id: str
    transaction_date: datetime
    amount: float | None
    transaction_status: str
    payment_channel: str | None
    state: str | None
    reason: str | None
    canonical_id: int | None
    published_at: AwareDatetime | None
    model_state: str
    prediction: ReplayPrediction | None


class ReplayTransactions(Schema):
    items: list[ReplayTransaction]


class ReplayMerchantDay(ReplayPrediction):
    merchant_id: str
    day: CalendarDate
    n_tx: int | None
    health: float | None


class ReplayMerchantDays(Schema):
    run_id: UUID | None
    items: list[ReplayMerchantDay]


class IngestionStatus(Schema):
    received: int | None
    processed: AwareDatetime | None
    published: AwareDatetime | None
    profiling: int | None
    insights: AwareDatetime | None
    ingestion_worker: str | None


class ReplayProgress(Schema):
    phase: str
    cursor: int
    completed_through: CalendarDate | None
    current_day: CalendarDate | None
    total: str | None


class LiveStatus(Schema):
    ingestion: IngestionStatus
    detection: DetectionStatus
    replay: ReplayProgress | None
    intraday: IntradayStatus


class LiveMetrics(Schema):
    payments_per_second: float
    publication_p95_ms: float | None
    pending_publications: int
