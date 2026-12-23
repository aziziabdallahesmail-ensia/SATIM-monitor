"""Validated monitoring requests and explicit, card-free response contracts."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Dimension = Literal["merchant_id", "merchant_category", "payment_channel", "transaction_status"]
Granularity = Literal["daily", "hourly"]
AnomalyType = Literal[
    "DROP_VOLUME", "SPIKE_AMOUNT", "SPIKE_DECLINED", "INTERRUPTION", "ATYPICAL_SURGE"
]
Criticality = Literal["low", "medium", "high", "critical"]


class Schema(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ActivityFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    merchant_id: str | None = Field(default=None, min_length=1, max_length=200)
    start_date: date | None = None
    end_date: date | None = None
    merchant_category: str | None = Field(default=None, min_length=1, max_length=200)
    payment_channel: str | None = Field(default=None, min_length=1, max_length=200)
    transaction_status: str | None = Field(default=None, min_length=1, max_length=200)
    source_split: Literal["train", "test", "live"] | None = None

    @model_validator(mode="after")
    def valid_period(self):
        for value in (self.start_date, self.end_date):
            if value and not 1901 <= value.year <= 9998:
                raise ValueError("Dates must be between 1901 and 9998")
        if self.start_date and self.end_date:
            if self.start_date > self.end_date:
                raise ValueError("start_date must not exceed end_date")
            if (self.end_date - self.start_date).days >= 366:
                raise ValueError("Select at most 366 days")
        return self


def filter_values(value) -> list | None:
    """A filter as a list of accepted values: single-value filters (the console) and
    multi-value filters (reports) share every query path. ``None`` means no filter."""
    if value is None or value == []:
        return None
    return list(value) if isinstance(value, list | tuple) else [value]


class Coverage(Schema):
    start_date: date | None
    end_date: date | None


class Freshness(Schema):
    latest_transaction_at: datetime | None
    last_processed_at: datetime | None
    last_published_at: datetime | None
    worker_heartbeat_at: datetime | None
    state: Literal["current", "stale", "catching_up", "empty"]
    data_available: bool


class Context(Schema):
    version: str
    timezone: str = "Africa/Algiers"
    filters: ActivityFilters
    coverage: Coverage
    freshness: Freshness


class Metrics(Schema):
    transaction_count: int = 0
    total_amount: Decimal = Decimal(0)
    average_amount: Decimal | None = None
    active_merchants: int = 0
    accepted_count: int = 0
    declined_count: int = 0
    declined_rate: float | None = None


class Summary(Schema):
    context: Context
    current: Metrics
    previous: Metrics
    previous_period: Coverage
    change_percent: dict[str, float | None]


class TrendPoint(Metrics):
    timestamp: datetime


class Trends(Schema):
    context: Context
    granularity: Granularity
    items: list[TrendPoint]


class GroupMetrics(Metrics):
    key: str


class Breakdown(Schema):
    context: Context
    group_by: Dimension
    total_groups: int
    items: list[GroupMetrics]


class FilterOptions(Schema):
    context: Context
    merchant_ids: list[str]
    merchant_categories: list[str]
    payment_channels: list[str]
    transaction_statuses: list[str]
    source_splits: list[str]


class Merchant(Metrics):
    merchant_id: str
    merchant_categories: list[str]
    payment_channels: list[str]
    last_transaction_at: datetime | None


class MerchantList(Schema):
    context: Context
    total: int
    limit: int
    offset: int
    items: list[Merchant]


class MerchantDetail(Schema):
    merchant: Merchant
    summary: Summary
    status_breakdown: list[GroupMetrics]
    channel_breakdown: list[GroupMetrics]


class Transaction(Schema):
    transaction_id: int
    merchant_id: str
    timestamp: datetime
    transaction_day: date
    amount: Decimal
    payment_channel: str
    transaction_status: str
    merchant_category: str
    quality_flags: list[str]
    source_split: Literal["train", "test", "live"]
    processing_state: Literal["pending", "published"]


class TransactionList(Schema):
    context: Context
    total: int
    limit: int
    offset: int
    items: list[Transaction]


class TransactionDetail(Schema):
    version: str
    source_id: int
    canonical_id: int | None
    is_duplicate: bool
    processing_state: str
    reason: str | None
    quality_flags: list[str]
    transaction: Transaction | None


Level = Literal["higher", "lower", "usual"]


class TransactionContext(Schema):
    """How a payment and its day compare with the merchant's own recent activity.

    The reference is the merchant's previous ``baseline_days`` calendar days. Levels use
    simple operator-facing rules: an amount or daily volume at least 1.5x (or at most
    0.5x) the usual level is "higher"/"lower"; a daily rejection rate at least five
    percentage points above usual, on a day with five or more payments, is "higher".
    """

    source_id: int
    merchant_id: str
    day: date
    baseline_start: date
    baseline_end: date
    baseline_days: int
    reference_days: int
    evaluated_through: datetime | None
    usual: Metrics
    same_day: Metrics
    usual_transactions_per_day: float | None
    amount_ratio: float | None
    amount_level: Level | None
    volume_ratio: float | None
    volume_level: Level | None
    rejection_rate_change: float | None
    rejection_level: Level | None


class Anomaly(Schema):
    """An anomaly episode detected by the AI engine (consecutive flagged merchant-days).

    ``anomaly_type`` uses the official taxonomy; ``engine_signal`` keeps the engine's
    finer signal code. ``score`` is the engine's 0-100 score divided by 100.
    ``type_confidence`` / ``type_scores`` come from ``anomaly_typing`` (share of the
    incident's detector evidence per type); ``type_runner_up`` is set for mixed incidents.
    """

    id: str
    merchant_id: str
    period: Coverage
    anomaly_type: AnomalyType
    score: float
    criticality: Criticality
    # predicted over the whole incident: share of detector evidence per official type
    type_confidence: float | None = None
    type_scores: dict[AnomalyType, float] | None = None
    type_runner_up: AnomalyType | None = None
    engine_signal: str | None = None
    days: int | None = None
    merchant_category: str | None = None
    source_split: Literal["train", "test", "live"] | None = None
    run_id: str | None = None
    cutoff: date | None = None
    impact_dzd: float | None = None
    owner: str | None = None
    headline: str | None = None


class AnomalyExplanation(Schema):
    affected_indicator: str
    observed_value: Decimal
    reference_value: Decimal
    contributing_factors: list[str]
    explanation: str
    explanation_fr: str | None = None
    recommended_action: str | None = None
    estimated_impact_dzd: Decimal | None = None
    explained_day: date | None = None
    evidence: float | None = None
    incident_id: str | None = None


class AnomalyList(Schema):
    availability: Literal["available", "not_configured"] = "not_configured"
    message: str = "Detection unavailable"
    total: int | None = None
    items: list[Anomaly] = Field(default_factory=list)
    limit: int
    offset: int


class Submission(Schema):
    file: str
    rows: int
    flagged: int
    sha256: str


class ModelCard(Schema):
    selected_model: str
    selected_by: str | None
    consensus_members: list[str]
    held_out_test_metrics: dict[str, float]
    forecast_members: list[str]
    flagged_days: int
    episodes: int
    submission: Submission | None


class Operator(Schema):
    subject: str
    authentication: Literal["backend_token"]
    role: Literal["operator", "admin"]


class DetectionStatus(Schema):
    mode: Literal["database", "artifacts"]
    state: str
    worker_state: str | None
    heartbeat_at: datetime | None
    error_code: str | None
    pending: bool
    target_cutoff: date | None
    completed_through: date | None
    run_id: str | None
    completed_at: datetime | None
    training_cutoff: date | None
    reference_checksum: str | None
    reference_update_required: int | None
    unit: Literal["merchant_day"]
    timezone: Literal["Africa/Algiers"]


class MerchantDayDetection(Schema):
    score: float
    is_anomaly: bool
    episode_id: str | None
    signal: str | None


class IntradayAssessment(Schema):
    merchant_id: str
    merchant_category: str | None
    state: Literal["scored", "insufficient_history"]
    signal: Literal["DROP_VOLUME", "SURGE_VOLUME", "SPIKE_DECLINED"] | None
    count: int
    declined: int
    reference_days: int
    baseline_source: (
        Literal["recent_same_weekday", "extended_same_weekday", "recent_day_type"] | None
    ) = None
    reference_start: date | None = None
    reference_end: date | None = None
    expected_count: float | None = None
    expected_rejection_rate: float | None = None


class IntradayStatus(Schema):
    id: str | None = None
    state: Literal["waiting", "current", "ingestion_delayed", "stale", "outside_period", "disabled"]
    day: date | None = None
    evaluated_through: datetime | None = None


class IntradaySnapshot(IntradayStatus):
    items: list[IntradayAssessment] = Field(default_factory=list)


class TransactionDetection(Schema):
    transaction_id: int
    state: Literal[
        "pending",
        "awaiting_day_close",
        "evaluated",
        "excluded_model_input",
        "reference_update_required",
        "evaluation_only",
    ]
    unit: Literal["merchant_day"]
    merchant_id: str | None
    day: date | None
    run_id: str | None
    result: MerchantDayDetection | None
    intraday: IntradaySnapshot | None = None
