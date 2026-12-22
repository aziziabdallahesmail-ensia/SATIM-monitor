"""PostgreSQL storage and transactional processing state."""

import os
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .config import UserError
from .preprocessing import Artifact

ROOT = Path(__file__).resolve().parents[2]
# Official CSVs live in the repository-level `data/` folder (shared by the whole
# platform); the container copies them to /app/data. TECHNOCRAFT_DATA_DIR overrides.
DATA_DIR = Path(
    os.environ.get("TECHNOCRAFT_DATA_DIR")
    or (ROOT / "data" if (ROOT / "data").is_dir() else ROOT.parent / "data")
)


class Store:
    def __init__(self, dsn: str):
        self.pool = ConnectionPool(
            dsn,
            min_size=1,
            max_size=4,
            open=False,
            kwargs={"row_factory": dict_row, "connect_timeout": 10},
        )

    def open(self):
        self.pool.open(wait=True, timeout=15)
        return self

    def close(self):
        self.pool.close()

    @contextmanager
    def connection(self):
        with self.pool.connection() as connection:
            yield connection

    def bootstrap(self):
        with self.connection() as conn:
            conn.execute((ROOT / "db/bootstrap.sql").read_text(), prepare=False)
            conn.execute((ROOT / "db/assistant.sql").read_text(), prepare=False)
            conn.execute((ROOT / "db/activity_metrics.sql").read_text(), prepare=False)

    def training_rows(self):
        with self.connection() as conn:
            with conn.cursor(name="training_artifact_rows") as cur:
                cur.execute(
                    "select * from public.training_transactions "
                    "where source_split = 'train' order by id"
                )
                yield from cur

    def artifact(self, version: str) -> Artifact:
        with self.connection() as conn:
            row = conn.execute(
                "select manifest from pipeline.artifacts where version = %s", (version,)
            ).fetchone()
        if row is None:
            raise UserError("Preprocessing artifact missing; run technocraft fit")
        return Artifact.from_dict(row["manifest"])

    def save_artifact(self, artifact: Artifact):
        with self.connection() as conn:
            existing = conn.execute(
                "select checksum from pipeline.artifacts where version = %s", (artifact.version,)
            ).fetchone()
            if existing and existing["checksum"] != artifact.checksum:
                raise UserError("Artifact version is immutable; use a new preprocessing version")
            conn.execute(
                "insert into pipeline.artifacts(version, checksum, manifest) values "
                "(%s,%s,%s) on conflict (version) do nothing",
                (artifact.version, artifact.checksum, Jsonb(artifact.to_dict())),
            )
            columns = [
                sql.SQL("{} {}").format(
                    sql.Identifier(name),
                    sql.SQL("double precision not null" if name == "amount" else "bigint not null"),
                )
                for name in artifact.feature_names
            ]
            conn.execute(
                sql.SQL(
                    "create table if not exists feast_offline.{} ("
                    "transaction_id bigint primary key, "
                    "event_timestamp timestamptz not null, "
                    "created_at timestamptz not null default now(), {})"
                ).format(
                    sql.Identifier(f"transaction_features_{artifact.version}"),
                    sql.SQL(",").join(columns),
                )
            )
        self.secure_feature_tables()

    def secure_feature_tables(self):
        with self.connection() as conn:
            tables = conn.execute(
                "select schemaname, tablename from pg_tables where "
                "schemaname in ('feast_offline','feast_online','feast_registry')"
            )
            for row in tables.fetchall():
                target = sql.Identifier(row["schemaname"], row["tablename"])
                conn.execute(sql.SQL("alter table {} enable row level security").format(target))
                conn.execute(
                    sql.SQL(
                        "grant select,insert,update,delete on {} to technocraft_runtime"
                    ).format(target)
                )
                exists = conn.execute(
                    "select 1 from pg_policies where schemaname=%s and "
                    "tablename=%s and policyname='backend_access'",
                    (row["schemaname"], row["tablename"]),
                ).fetchone()
                if not exists:
                    conn.execute(
                        sql.SQL(
                            "create policy backend_access on {} "
                            "to technocraft_runtime using (true) "
                            "with check (true)"
                        ).format(target)
                    )

    def pending_features(self, artifact: Artifact, ids: list[int]):
        if not ids:
            return []
        with self.connection() as conn:
            return conn.execute(
                sql.SQL(
                    "select f.* from feast_offline.{} f join "
                    "pipeline.cleaned_transactions c on c.transaction_id=f.transaction_id "
                    "where c.version=%s and c.transaction_id=any(%s) and c.published_at is null "
                    "order by f.transaction_id"
                ).format(sql.Identifier(f"transaction_features_{artifact.version}")),
                (artifact.version, ids),
            ).fetchall()

    def mark_published(self, version: str, ids: list[int]):
        if not ids:
            return
        with self.connection() as conn:
            conn.execute(
                "update pipeline.cleaned_transactions set published_at=now() "
                "where version=%s and transaction_id=any(%s)",
                (version, ids),
            )
            conn.execute(
                "update pipeline.transaction_results set state = case when "
                "source_id=canonical_id then 'published' else 'duplicate' end "
                "where version=%s and canonical_id=any(%s) and state='pending'",
                (version, ids),
            )

    def heartbeat(self, group: str, version: str, state: str, retries=0, error=None):
        with self.connection() as conn:
            conn.execute(
                "insert into pipeline.worker_state(consumer_group,version,state,"
                "retry_count,error_code) values (%s,%s,%s,%s,%s) "
                "on conflict (consumer_group) do update set heartbeat_at=now(),"
                "state=excluded.state,retry_count=excluded.retry_count,"
                "error_code=excluded.error_code",
                (group, version, state, retries, error),
            )

    def transaction_result(self, version: str, source_id: int):
        with self.connection() as conn:
            return conn.execute(
                "select r.source_id,r.canonical_id,r.state,r.reason,"
                "r.quality_flags,c.published_at from pipeline.transaction_results r "
                "left join pipeline.cleaned_transactions c on c.version=r.version "
                "and c.transaction_id=r.canonical_id where r.version=%s "
                "and r.source_id=%s",
                (version, source_id),
            ).fetchone()

    def status(self, version: str):
        with self.connection() as conn:
            counts = conn.execute(
                "select state,count(*) as count from pipeline.transaction_results "
                "where version=%s group by state",
                (version,),
            ).fetchall()
            workers = conn.execute(
                "select consumer_group,version,heartbeat_at,state,retry_count,"
                "error_code from pipeline.worker_state where version=%s",
                (version,),
            ).fetchall()
            totals = conn.execute(
                "select (select count(*) from public.training_transactions) "
                "as source_transactions, (select count(*) from pipeline.labels) "
                "as ingested_labels, (select count(*) from public.training_labels) "
                "as source_labels, (select count(*) from pipeline.cleaned_transactions "
                "where version=%s) as cleaned_transactions, (select count(*) "
                "from pipeline.cleaned_transactions where version=%s and "
                "published_at is null) as pending_publications",
                (version, version),
            ).fetchone()
            events = conn.execute(
                "select state,count(*) as count from pipeline.events where "
                "version=%s group by state",
                (version,),
            ).fetchall()
            latency = conn.execute(
                "select percentile_cont(0.95) within group (order by "
                "extract(epoch from (processed_at-source_time))*1000) as p95_ms "
                "from (select * from pipeline.events where version=%s and not "
                "snapshot and state='processed' and source_time is not null "
                "order by processed_at desc limit 1000) recent",
                (version,),
            ).fetchone()
            storage = conn.execute(
                "select name,pg_total_relation_size(cast(name as regclass)) as bytes "
                "from unnest(array["
                "'feast_offline.detection_features_v1','pipeline.detection_days',"
                "'pipeline.merchant_daily_metrics','pipeline.merchant_hourly_metrics',"
                "'pipeline.published_payment_minutes',"
                "'pipeline.profiling_memberships','pipeline.events']) as name"
            ).fetchall()
            timing = conn.execute(
                "select extract(epoch from(completed_at-created_at)) as seconds "
                "from pipeline.detection_runs where version=%s and state='completed' "
                "order by completed_at desc limit 1",
                (version,),
            ).fetchone()
        return {
            "version": version,
            **totals,
            "records": {r["state"]: r["count"] for r in counts},
            "events": {r["state"]: r["count"] for r in events},
            "workers": workers,
            "processing_p95_ms": latency["p95_ms"],
            "last_detection_seconds": timing["seconds"] if timing else None,
            "stored_bytes": {row["name"]: row["bytes"] for row in storage},
        }


def preflight(dsn: str) -> dict:
    with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=10) as conn:
        config = conn.execute(
            "select current_setting('wal_level') as wal_level, "
            "current_setting('max_replication_slots')::int as max_slots, "
            "current_setting('server_version') as version, "
            "(select count(*) from pg_replication_slots) as used_slots, "
            "(select rolreplication or rolsuper from pg_roles where "
            "rolname=current_user) as replication_allowed"
        ).fetchone()
        config["ready"] = config["wal_level"] == "logical" and config["replication_allowed"]
        return config


def remove_duplicate_index(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        if not conn.execute(
            "select to_regclass('pipeline.cleaned_transactions_day_idx') is not null"
        ).fetchone()[0]:
            return
        equivalent = conn.execute(
            """select exists (
                select from pg_index keep join pg_index old using (indrelid)
                join pg_class a on a.oid=keep.indexrelid
                join pg_class b on b.oid=old.indexrelid
                where keep.indexrelid=to_regclass('pipeline.pipeline_monitoring_day_idx')
                and old.indexrelid=to_regclass('pipeline.cleaned_transactions_day_idx')
                and keep.indrelid=to_regclass('pipeline.cleaned_transactions')
                and keep.indisvalid and keep.indisready
                and not old.indisunique and not old.indisprimary and not old.indisexclusion
                and a.relam=b.relam and keep.indkey=old.indkey
                and keep.indnkeyatts=old.indnkeyatts and keep.indclass=old.indclass
                and keep.indoption=old.indoption and keep.indcollation=old.indcollation
                and keep.indpred is null and old.indpred is null
                and keep.indexprs is null and old.indexprs is null
                and not exists(select from pg_constraint where conindid=old.indexrelid)
            )"""
        ).fetchone()[0]
        if not equivalent:
            raise UserError("The candidate index differs from the retained index")
        conn.execute("set lock_timeout = '5s'")
        conn.execute("drop index concurrently if exists pipeline.cleaned_transactions_day_idx")
