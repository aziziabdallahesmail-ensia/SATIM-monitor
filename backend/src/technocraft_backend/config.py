"""Environment configuration. Connection strings are never included in API responses."""

import os
import re
from dataclasses import dataclass


class UserError(ValueError):
    """A safe, application-authored error message suitable for command output."""


@dataclass(frozen=True)
class Settings:
    database_url: str
    api_token: str
    version: str = "v1"
    kafka_servers: str = "127.0.0.1:59092"
    topic_prefix: str = "satim"
    connect_url: str = "http://127.0.0.1:18083"
    consumer_group: str = "satim-features-v1"
    connector_name: str = "satim-postgres"
    slot_name: str = "satim_backend"
    publication_name: str = "satim_backend"
    cdc_database_url: str = ""
    setup_database_url: str = ""
    api_database_url: str = ""
    cors_origins: tuple[str, ...] = ()
    profiling_interval_seconds: int = 300
    detection_interval_seconds: int = 60
    detection_grace_seconds: int = 300
    detection_model_timeout_seconds: int = 900
    detection_termination_grace_seconds: int = 10
    cdc_batch_size: int = 100
    cdc_batch_timeout_ms: int = 1000
    detection_fast_path_enabled: bool = True
    live_events_enabled: bool = True
    use_incremental_aggregates: bool = True
    detection_results_source: str = "database"
    assistant_enabled: bool = False
    assistant_database_url: str = ""
    google_api_key: str = ""
    assistant_model: str = "gemini-4-hydrogen"
    # Critical-anomaly email alerts (alerts.py). Empty smtp_host = delivery not configured.
    alerts_enabled: bool = True
    alert_lookback_days: int = 2
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_security: str = "starttls"
    alert_sender: str = "SATIM Monitor <alerts@satim.local>"
    console_url: str = "http://127.0.0.1:8080"
    simulation_id: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = os.environ.get("DATABASE_URL", "")
        api_token = os.environ.get("API_TOKEN", "")
        version = os.environ.get("PREPROCESSING_VERSION", "v1")
        prefix = os.environ.get("KAFKA_TOPIC_PREFIX", "satim")
        if not database_url:
            raise UserError("DATABASE_URL is required")
        if len(api_token) < 16:
            raise UserError("API_TOKEN must contain at least 16 characters")
        if not re.fullmatch(r"v[0-9]+", version):
            raise UserError("PREPROCESSING_VERSION must be v followed by digits")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", prefix):
            raise UserError("KAFKA_TOPIC_PREFIX must be a lowercase identifier")
        try:
            profiling_interval = int(os.environ.get("PROFILING_INTERVAL_SECONDS", "300"))
        except ValueError as exc:
            raise UserError("PROFILING_INTERVAL_SECONDS must be an integer") from exc
        if not 30 <= profiling_interval <= 3600:
            raise UserError("PROFILING_INTERVAL_SECONDS must be between 30 and 3600")
        try:
            detection_interval = int(os.environ.get("DETECTION_INTERVAL_SECONDS", "60"))
            detection_grace = int(os.environ.get("DETECTION_GRACE_SECONDS", "300"))
            model_timeout = int(os.environ.get("DETECTION_MODEL_TIMEOUT_SECONDS", "900"))
            termination_grace = int(os.getenv("DETECTION_TERMINATION_GRACE_SECONDS", "10"))
            batch_size = int(os.getenv("CDC_BATCH_SIZE", "100"))
            batch_timeout = int(os.getenv("CDC_BATCH_TIMEOUT_MS", "1000"))
        except ValueError as exc:
            raise UserError("Detection intervals must be integers") from exc
        if not 10 <= detection_interval <= 3600 or not 0 <= detection_grace <= 3600:
            raise UserError("Invalid detection interval or midnight grace")
        if not 1 <= model_timeout <= 86400:
            raise UserError("DETECTION_MODEL_TIMEOUT_SECONDS must be between 1 and 86400")
        if not 1 <= termination_grace <= 30:
            raise UserError("DETECTION_TERMINATION_GRACE_SECONDS must be between 1 and 30")
        if not 1 <= batch_size <= 500 or not 1 <= batch_timeout <= 1000:
            raise UserError("CDC batch size must be 1–500 and timeout must be 1–1000 ms")
        results_source = os.environ.get("DETECTION_RESULTS_SOURCE", "database")
        if results_source not in ("database", "artifacts"):
            raise UserError("DETECTION_RESULTS_SOURCE must be database or artifacts")
        try:
            smtp_port = int(os.environ.get("SMTP_PORT", "587"))
            lookback = int(os.environ.get("ALERT_LOOKBACK_DAYS", "2"))
        except ValueError as exc:
            raise UserError("SMTP_PORT and ALERT_LOOKBACK_DAYS must be integers") from exc
        if not 1 <= smtp_port <= 65535 or not 0 <= lookback <= 30:
            raise UserError("SMTP_PORT must be 1-65535 and ALERT_LOOKBACK_DAYS 0-30")
        smtp_security = os.environ.get("SMTP_SECURITY", "starttls").lower()
        if smtp_security not in ("starttls", "ssl", "none"):
            raise UserError("SMTP_SECURITY must be starttls, ssl or none")
        return cls(
            simulation_id=os.environ.get("SIMULATION_ID", ""),
            database_url=database_url,
            api_token=api_token,
            version=version,
            kafka_servers=os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:59092"),
            topic_prefix=prefix,
            connect_url=os.environ.get("KAFKA_CONNECT_URL", "http://127.0.0.1:18083"),
            consumer_group=os.environ.get("KAFKA_CONSUMER_GROUP", f"satim-features-{version}"),
            connector_name=os.environ.get("DEBEZIUM_CONNECTOR_NAME", "satim-postgres"),
            slot_name=os.environ.get("DEBEZIUM_SLOT_NAME", "satim_backend"),
            publication_name=os.environ.get("DEBEZIUM_PUBLICATION_NAME", "satim_backend"),
            cdc_database_url=os.environ.get("CDC_DATABASE_URL", "") or database_url,
            setup_database_url=os.environ.get("SETUP_DATABASE_URL", "") or database_url,
            api_database_url=os.environ.get("API_DATABASE_URL", "") or database_url,
            profiling_interval_seconds=profiling_interval,
            detection_interval_seconds=detection_interval,
            detection_grace_seconds=detection_grace,
            detection_model_timeout_seconds=model_timeout,
            detection_termination_grace_seconds=termination_grace,
            cdc_batch_size=batch_size,
            cdc_batch_timeout_ms=batch_timeout,
            detection_fast_path_enabled=os.getenv("DETECTION_FAST_PATH_ENABLED", "true").lower()
            == "true",
            live_events_enabled=os.getenv("LIVE_EVENTS_ENABLED", "true").lower() == "true",
            use_incremental_aggregates=os.getenv("USE_INCREMENTAL_AGGREGATES", "true").lower()
            == "true",
            detection_results_source=results_source,
            assistant_enabled=os.environ.get("ASSISTANT_ENABLED", "false").lower() == "true",
            assistant_database_url=os.environ.get("ASSISTANT_DATABASE_URL", ""),
            google_api_key=os.environ.get("GOOGLE_API_KEY", ""),
            assistant_model=os.environ.get("ASSISTANT_MODEL", "gemini-4-hydrogen"),
            alerts_enabled=os.environ.get("ALERTS_ENABLED", "true").lower() == "true",
            alert_lookback_days=lookback,
            smtp_host=os.environ.get("SMTP_HOST", ""),
            smtp_port=smtp_port,
            smtp_username=os.environ.get("SMTP_USERNAME", ""),
            smtp_password=os.environ.get("SMTP_PASSWORD", ""),
            smtp_security=smtp_security,
            alert_sender=os.environ.get("ALERT_SENDER", "") or "SATIM Monitor <alerts@satim.local>",
            console_url=os.environ.get("CONSOLE_URL", "") or "http://127.0.0.1:8080",
            cors_origins=tuple(
                origin.strip()
                for origin in os.environ.get("CORS_ORIGINS", "").split(",")
                if origin.strip()
            ),
        )

    @property
    def topics(self) -> list[str]:
        return [
            f"{self.topic_prefix}.public.training_transactions",
            f"{self.topic_prefix}.public.training_labels",
        ]
