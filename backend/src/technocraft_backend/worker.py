"""Kafka consumer with manual offset commits and bounded, recoverable retries."""

import logging
import signal
import threading
import time

import psycopg
from confluent_kafka import Consumer, KafkaException, TopicPartition

from .config import Settings
from .db import Store
from .feature_store import Features
from .pipeline import Pipeline

logger = logging.getLogger(__name__)


def run(settings: Settings):
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    store = Store(settings.database_url).open()
    consumer = Consumer(
        {
            "bootstrap.servers": settings.kafka_servers,
            "group.id": settings.consumer_group,
            "group.instance.id": f"{settings.consumer_group}-writer",
            "session.timeout.ms": 10000,
            "heartbeat.interval.ms": 3000,
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "auto.offset.reset": "earliest",
            "max.poll.interval.ms": 300_000,
            "allow.auto.create.topics": False,
        }
    )
    try:
        # One writer also protects Feast PostgreSQL's same-key concurrent-write limitation.
        with psycopg.connect(settings.database_url, autocommit=True) as lease:
            locked = lease.execute(
                "select pg_try_advisory_lock(hashtextextended('technocraft_feature_writer',0))"
            ).fetchone()[0]
            if not locked:
                raise RuntimeError("Another feature writer is already active")
            artifact = store.artifact(settings.version)
            pipeline = Pipeline(store, artifact, Features(settings.database_url, artifact))

            def on_assign(client, partitions):
                for position in client.committed(partitions, timeout=10):
                    low, _ = client.get_watermark_offsets(position, timeout=10)
                    if 0 <= position.offset < low:
                        raise RuntimeError("Kafka retention gap; request a source resnapshot")
                client.assign(partitions)

            consumer.subscribe(settings.topics, on_assign=on_assign)
            while not stop.is_set():
                lease.execute("select 1")  # Losing the lock connection terminates this writer.
                store.heartbeat(settings.consumer_group, settings.version, "running")
                messages = consumer.consume(
                    num_messages=settings.cdc_batch_size,
                    timeout=settings.cdc_batch_timeout_ms / 1000,
                )
                if not messages:
                    continue
                if any(message.error() for message in messages):
                    raise KafkaException(next(m.error() for m in messages if m.error()))
                batch = [(m.topic(), m.partition(), m.offset(), m.value()) for m in messages]
                retries = 0
                while not stop.is_set():
                    try:
                        pipeline.process(batch)
                        positions = {}
                        for message in messages:
                            key = (message.topic(), message.partition())
                            positions[key] = max(positions.get(key, 0), message.offset() + 1)
                        consumer.commit(
                            offsets=[
                                TopicPartition(topic, partition, offset)
                                for (topic, partition), offset in positions.items()
                            ],
                            asynchronous=False,
                        )
                        break
                    except Exception as exc:
                        retries += 1
                        code = type(exc).__name__
                        logger.warning("Batch retry %d (%s); source payload omitted", retries, code)
                        try:
                            store.heartbeat(
                                settings.consumer_group, settings.version, "retrying", retries, code
                            )
                        except Exception:
                            pass
                        assignment = consumer.assignment()
                        consumer.pause(assignment)
                        deadline = time.monotonic() + min(60, 2 ** min(retries, 6))
                        while time.monotonic() < deadline and not stop.is_set():
                            lease.execute("select 1")
                            # Retain any records delivered from librdkafka's buffered fetches.
                            extra = consumer.poll(0.2)
                            if extra is not None:
                                if extra.error():
                                    raise KafkaException(extra.error()) from None
                                messages.append(extra)
                                batch.append(
                                    (
                                        extra.topic(),
                                        extra.partition(),
                                        extra.offset(),
                                        extra.value(),
                                    )
                                )
                        consumer.resume(consumer.assignment())
            store.heartbeat(settings.consumer_group, settings.version, "stopped")
    finally:
        consumer.close()
        store.close()
