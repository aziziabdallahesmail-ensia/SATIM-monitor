"""Card-free, versioned profiling contracts. All monetary values remain Decimal."""

from datetime import date, datetime
from typing import Literal

from pydantic import Field

from .schemas import Context, GroupMetrics, Metrics, Schema, TrendPoint

Eligibility = Literal["eligible", "insufficient_history", "inactive", "constant_activity"]


class ProfileMetrics(Metrics):
    active_days: int = 0
    average_daily_transactions: float = 0
    daily_count_variability: float | None = None
    seven_day_growth_percent: float | None = None


class ProfileMembership(Schema):
    run_id: int
    cluster_id: int | None = None
    distance: float | None = None
    cutoff_at: datetime
    eligibility: Eligibility


class MerchantProfile(Schema):
    merchant_id: str
    start_date: date
    end_date: date
    first_seen: date
    last_transaction_at: datetime
    latest_day_provisional: bool
    eligibility: Eligibility
    metrics: ProfileMetrics
    series: list[TrendPoint]
    normalized_counts: list[float]
    channel_breakdown: list[GroupMetrics] = Field(default_factory=list)
    category_breakdown: list[GroupMetrics] = Field(default_factory=list)
    membership: ProfileMembership | None = None
    context: Context | None = None


class ProfilingConfig(Schema):
    algorithm: str | None = None
    window_days: int | None = None
    normalization: str | None = None
    random_state: int | None = None
    n_init: int | None = None
    max_iter: int | None = None
    max_iter_barycenter: int | None = None
    sakoe_chiba_radius: int | None = None
    min_clusters: int | None = None
    max_clusters: int | None = None
    min_cluster_members: int | None = None
    implementation_version: int | None = None


class ProfilingRunInfo(Schema):
    id: int
    version: str
    state: Literal["completed", "insufficient_data"]
    start_date: date
    end_date: date
    cutoff_at: datetime
    created_at: datetime
    cluster_count: int
    merchant_count: int
    duration_ms: int
    latest_day_provisional: bool
    silhouette_score: float | None = None
    candidate_scores: dict[str, float] = Field(default_factory=dict)
    config: ProfilingConfig


class ClusterSummary(Schema):
    cluster_id: int
    name: str
    member_count: int
    centroid: list[float]
    metrics: ProfileMetrics
    channel_breakdown: list[GroupMetrics]
    category_breakdown: list[GroupMetrics]
    representative_merchant_id: str


class ProfilingOverview(Schema):
    state: Literal["warming_up", "current", "catching_up", "stale", "insufficient_data"]
    refresh_interval_seconds: int = 300
    run: ProfilingRunInfo | None = None
    worker_heartbeat_at: datetime | None = None
    error_code: str | None = None
    input_changed: bool = False
    unclustered_counts: dict[str, int] = Field(default_factory=dict)
    clusters: list[ClusterSummary] = Field(default_factory=list)


class ClusterMember(Schema):
    profile: MerchantProfile
    distance: float


class ClusterDetail(Schema):
    run: ProfilingRunInfo
    cluster: ClusterSummary
    total: int
    limit: int
    offset: int
    items: list[ClusterMember]
