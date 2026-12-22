"""Atomic historical writes followed by resumable, idempotent Feast publication."""

from psycopg import sql
from psycopg.types.json import Jsonb

from .cdc import decode
from .db import Store
from .preprocessing import Artifact, InvalidRecord, label_date, text, transform


def insert_rows(conn, schema, table, columns, rows, *, on_conflict="", returning=""):
    """Insert bounded groups so retrying a buffered Kafka batch keeps parameter counts safe."""
    result = []
    for start in range(0, len(rows), 500):
        batch = rows[start : start + 500]
        placeholders = sql.SQL("({})").format(sql.SQL(",").join(sql.Placeholder() for _ in columns))
        query = sql.SQL("insert into {} ({}) values {} {} {}").format(
            sql.Identifier(schema, table),
            sql.SQL(",").join(map(sql.Identifier, columns)),
            sql.SQL(",").join(placeholders for _ in batch),
            sql.SQL(on_conflict),
            sql.SQL(returning),
        )
        cursor = conn.execute(query, [value for row in batch for value in row])
        if returning:
            result.extend(cursor.fetchall())
    return result


class Pipeline:
    def __init__(self, store: Store, artifact: Artifact, features):
        self.store, self.artifact, self.features = store, artifact, features

    def process(self, messages: list[tuple[str, int, int, bytes | None]]):
        """A return means it is safe for the caller to commit these Kafka offsets."""
        if not messages:
            return
        version = self.artifact.version
        parsed = []
        for topic, partition, offset, value in messages:
            try:
                event = decode(value, topic, partition, offset)
            except InvalidRecord as exc:
                parsed.append((topic, partition, offset, None, str(exc)))
            else:
                if event is not None:
                    parsed.append((topic, partition, offset, event, None))
        receipts = {
            event.row.get("id")
            for _, _, _, event, _ in parsed
            if event
            and event.operation in ("r", "c")
            and event.table == "training_transactions"
            and type(event.row.get("id")) is int
            and -(2**63) <= event.row["id"] < 2**63
        }
        with self.store.connection() as conn:
            saved = {
                r["source_id"]: (r["canonical_id"], r["state"], r["reason"])
                for r in conn.execute(
                    "select source_id,canonical_id,state,reason from pipeline.transaction_results "
                    "where version=%s and source_id=any(%s)",
                    (version, list(receipts)),
                )
            }
            cleaned_rows, rejected, labels, log = {}, {}, [], []
            canonical_ids = set()
            for topic, partition, offset, event, reason in parsed:
                try:
                    if event and event.operation not in ("r", "c"):
                        raise InvalidRecord("unsupported_source_mutation")
                    if event and event.table == "training_transactions":
                        source_id = event.row.get("id")
                        if type(source_id) is not int or source_id not in receipts or source_id < 1:
                            raise InvalidRecord("invalid_transaction_id")
                        if source_id in saved:
                            canonical, state, error = saved[source_id]
                            if state == "quarantined":
                                raise InvalidRecord(error)
                            if canonical is not None:
                                canonical_ids.add(canonical)
                        elif source_id in rejected:
                            raise InvalidRecord(rejected[source_id])
                        elif source_id not in cleaned_rows:
                            try:
                                cleaned_rows[source_id] = transform(
                                    event.row, self.artifact, cdc=True
                                )
                            except InvalidRecord as exc:
                                rejected[source_id] = str(exc)
                                raise
                    elif event:
                        merchant = text(event.row.get("merchant_id"))
                        flag = event.row.get("is_anomaly")
                        kind = text(event.row.get("anomaly_type"))
                        if not merchant or flag not in (0, 1) or not kind:
                            raise InvalidRecord("invalid_daily_label")
                        labels.append(
                            (merchant, label_date(event.row.get("date")), int(flag), kind)
                        )
                except InvalidRecord as exc:
                    reason = str(exc)
                log.append(
                    (
                        version,
                        topic,
                        partition,
                        offset,
                        event.table if event else None,
                        "quarantined" if reason else "prepared",
                        reason,
                        event.snapshot if event else False,
                        event.source_time if event else None,
                    )
                )

            inserted = insert_rows(
                conn,
                "pipeline",
                "cleaned_transactions",
                (
                    "version",
                    "transaction_id",
                    "fingerprint",
                    "merchant_id",
                    "event_timestamp",
                    "transaction_day",
                    "amount",
                    "categories",
                    "quality_flags",
                    "source_split",
                ),
                [
                    (
                        version,
                        k,
                        v.fingerprint,
                        v.merchant_id,
                        v.event_timestamp,
                        v.transaction_day,
                        v.amount,
                        Jsonb(v.categories),
                        Jsonb(v.quality_flags),
                        v.source_split,
                    )
                    for k, v in cleaned_rows.items()
                ],
                on_conflict="on conflict (version,fingerprint) do nothing",
                returning="returning transaction_id",
            )
            insert_rows(
                conn,
                "feast_offline",
                f"transaction_features_{version}",
                ("transaction_id", "event_timestamp", *self.artifact.feature_names),
                [
                    (
                        key,
                        cleaned_rows[key].event_timestamp,
                        *(cleaned_rows[key].features[name] for name in self.artifact.feature_names),
                    )
                    for row in inserted
                    if (key := row["transaction_id"])
                ],
                on_conflict="on conflict (transaction_id) do nothing",
            )
            canonical_by_fingerprint = {
                r["fingerprint"]: (r["transaction_id"], r["published_at"])
                for r in conn.execute(
                    "select fingerprint,transaction_id,published_at "
                    "from pipeline.cleaned_transactions where version=%s and fingerprint=any(%s)",
                    (version, [row.fingerprint for row in cleaned_rows.values()]),
                )
            }
            results = [(version, k, None, "quarantined", r, Jsonb([])) for k, r in rejected.items()]
            for key, cleaned in cleaned_rows.items():
                canonical, published = canonical_by_fingerprint[cleaned.fingerprint]
                state = (
                    ("published" if canonical == key else "duplicate") if published else "pending"
                )
                results.append((version, key, canonical, state, None, Jsonb(cleaned.quality_flags)))
                canonical_ids.add(canonical)
            insert_rows(
                conn,
                "pipeline",
                "transaction_results",
                ("version", "source_id", "canonical_id", "state", "reason", "quality_flags"),
                results,
            )
            insert_rows(
                conn,
                "pipeline",
                "labels",
                ("merchant_id", "date", "is_anomaly", "anomaly_type"),
                labels,
                on_conflict="on conflict (merchant_id,date) do nothing",
            )
            new_receipts = insert_rows(
                conn,
                "pipeline",
                "detection_receipts",
                ("version", "source_id"),
                [(version, key) for key in receipts],
                on_conflict="on conflict do nothing",
                returning="returning source_id",
            )
            label_offsets = {
                (topic, partition, offset)
                for topic, partition, offset, event, _ in parsed
                if event and event.table == "training_labels" and event.operation in ("r", "c")
            }
            new_events = insert_rows(
                conn,
                "pipeline",
                "events",
                (
                    "version",
                    "topic",
                    "partition",
                    "offset",
                    "source_table",
                    "state",
                    "reason",
                    "snapshot",
                    "source_time",
                ),
                log,
                on_conflict="on conflict do nothing",
                returning='returning topic,partition,"offset"',
            )
            revision = len(new_receipts) + sum(
                (r["topic"], r["partition"], r["offset"]) in label_offsets for r in new_events
            )
            if revision:
                conn.execute(
                    "insert into pipeline.detection_revisions as r(version,revision) "
                    "values (%s,%s) "
                    "on conflict (version) do update set revision=r.revision+excluded.revision",
                    (version, revision),
                )
        pending = self.store.pending_features(self.artifact, sorted(canonical_ids))
        if pending:
            self.features.publish(pending)
            self.store.mark_published(version, [row["transaction_id"] for row in pending])
        with self.store.connection() as conn:
            topics, partitions, offsets = zip(*(row[:3] for row in messages), strict=True)
            conn.execute(
                "update pipeline.events e set processed_at=clock_timestamp(),state='processed' "
                "from unnest(%s::text[],%s::integer[],%s::bigint[]) as m(topic,part,off) "
                "where e.version=%s and e.state='prepared' "
                'and (e.topic,e.partition,e."offset")=(m.topic,m.part,m.off)',
                (list(topics), list(partitions), list(offsets), version),
            )
