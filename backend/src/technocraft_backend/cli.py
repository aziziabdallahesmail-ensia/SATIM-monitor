"""uv run technocraft ..."""

import argparse
import csv
import json
import logging
import sys
import uuid
from pathlib import Path

from .config import Settings, UserError
from .db import DATA_DIR, Store, preflight, remove_duplicate_index
from .preprocessing import RAW_FIELDS, fit


def load_data(store: Store, directory: Path):
    with store.connection() as conn:
        if conn.execute("select count(*) as n from public.training_transactions").fetchone()["n"]:
            raise UserError("Transactions already exist; refusing to append another CSV copy")
        if not conn.execute("select count(*) as n from public.training_labels").fetchone()["n"]:
            with (directory / "y_train_labels.csv").open(newline="", encoding="utf-8-sig") as file:
                with conn.cursor().copy(
                    "copy public.training_labels "
                    "(merchant_id,date,is_anomaly,anomaly_type) from stdin"
                ) as copy:
                    for row in csv.DictReader(file):
                        copy.write_row(
                            (
                                row["merchant_id"],
                                row["date"],
                                int(row["is_anomaly"]),
                                row["anomaly_type"],
                            )
                        )
        with (directory / "X_train_transactions.csv").open(
            newline="", encoding="utf-8-sig"
        ) as file:
            with conn.cursor().copy(
                "copy public.training_transactions (merchant_id,masked_pan,"
                "transaction_date,amount,payment_channel,transaction_status,"
                "merchant_category,source_split) from stdin"
            ) as copy:
                for row in csv.DictReader(file):
                    copy.write_row(tuple(row[field] or None for field in RAW_FIELDS) + ("train",))


def initialize(settings: Settings, directory: Path = DATA_DIR):
    """Idempotent local Compose initialization, before HTTP and worker startup."""
    from .connector import publication, register
    from .feature_store import Features

    if not preflight(settings.cdc_database_url)["ready"]:
        raise UserError("PostgreSQL logical replication is not ready")
    store = Store(settings.setup_database_url).open()
    try:
        store.bootstrap()
        from .assistant_db import provision_reader

        provision_reader(store, settings)
        with store.connection() as conn:
            publication(conn, settings)
            count = conn.execute(
                "select count(*) as n from public.training_transactions"
            ).fetchone()["n"]
        if not count:
            load_data(store, directory)
            print("Imported official training transactions and labels", flush=True)
        else:
            print("Reusing existing source records", flush=True)
        with store.connection() as conn:
            fitted = conn.execute(
                "select 1 from pipeline.artifacts where version=%s", (settings.version,)
            ).fetchone()
        artifact = (
            store.artifact(settings.version)
            if fitted
            else fit(store.training_rows(), settings.version)
        )
        if not fitted:
            store.save_artifact(artifact)
        Features(settings.setup_database_url, artifact, initialize=True)
        from .detection_features import DetectionFeatures

        DetectionFeatures(store, settings.version, initialize=True)
        store.secure_feature_tables()
        print("Preprocessing artifact and Feast definitions ready", flush=True)
        register(settings)
        print("Debezium connector registered; initial snapshot/live capture ready", flush=True)
    finally:
        store.close()


def main():
    parser = argparse.ArgumentParser(description="SATIM backend operations")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in (
        "initialize",
        "preflight",
        "setup",
        "fit",
        "feast-apply",
        "connector",
        "worker",
        "status",
        "profile-once",
        "profile-worker",
        "detect-once",
        "detection-worker",
        "insights-worker",
        "intraday-worker",
        "remove-duplicate-index",
    ):
        sub.add_parser(name)
    loader = sub.add_parser("load-data")
    loader.add_argument("--directory", type=Path, default=DATA_DIR)
    replay = sub.add_parser("replay", help="Replay retained source topics with a separate group")
    replay.add_argument("--group", required=True)
    snapshot = sub.add_parser("snapshot", help="Request an incremental resnapshot for a rebuild")
    snapshot.add_argument("--confirm", action="store_true", required=True)
    admin = sub.add_parser("create-admin", help="Create an administrator who receives alerts")
    admin.add_argument("--name", required=True)
    admin.add_argument("--email", required=True)
    admin.add_argument("--no-alerts", action="store_true", help="Create without email alerts")
    admin.add_argument("--test", action="store_true", help="Send a test email afterwards")
    sub.add_parser("send-alerts", help="Email administrators about new critical anomalies now")
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        settings = Settings.from_env()
        if args.command == "remove-duplicate-index":
            remove_duplicate_index(settings.setup_database_url)
            return 0
        if args.command == "intraday-worker":
            from .intraday import run

            run(settings)
            return 0
        if args.command == "insights-worker":
            from .insights_worker import run

            run(settings)
            return 0
        if args.command in ("detect-once", "detection-worker"):
            from .detection_worker import run

            result = run(settings, once=args.command == "detect-once")
            if result:
                print(json.dumps(result))
            return 0
        if args.command in ("profile-once", "profile-worker"):
            from .profiling_worker import run

            result = run(settings, once=args.command == "profile-once")
            if result:
                print(json.dumps(result))
            return 0
        if args.command == "initialize":
            initialize(settings)
            return 0
        if args.command in ("create-admin", "send-alerts"):
            from . import alerts

            store = Store(settings.database_url).open()
            try:
                if args.command == "send-alerts":
                    print(json.dumps(alerts.dispatch(settings, store)))
                    return 0
                with store.connection() as conn:
                    try:
                        admin = alerts.create_admin(conn, args.name, args.email, not args.no_alerts)
                    except (ValueError, LookupError) as exc:
                        raise UserError(str(exc)) from None
                print(f"Administrator {admin['name']} <{admin['email']}> created")
                if args.test:
                    alerts.send(settings, [admin["email"]], *alerts.test_message(settings, admin))
                    print("Test email sent")
                return 0
            except alerts.AlertError as exc:
                raise UserError(str(exc)) from None
            finally:
                store.close()
        if args.command == "preflight":
            result = preflight(settings.cdc_database_url)
            print(json.dumps(result))
            return 0 if result["ready"] else 1
        if args.command in ("worker", "replay"):
            from dataclasses import replace

            from .worker import run

            if args.command == "replay":
                settings = replace(settings, consumer_group=args.group)
            run(settings)
            return 0
        if args.command == "serve":
            import uvicorn

            uvicorn.run(
                "technocraft_backend.api:create_app", factory=True, host=args.host, port=args.port
            )
            return 0
        if args.command == "connector":
            from .connector import register

            register(settings)
            print("Connector registered")
            return 0
        dsn = (
            settings.setup_database_url
            if args.command in ("setup", "fit", "feast-apply")
            else settings.database_url
        )
        store = Store(dsn).open()
        try:
            if args.command == "setup":
                from .connector import publication

                store.bootstrap()
                from .assistant_db import provision_reader

                provision_reader(store, settings)
                with store.connection() as conn:
                    publication(conn, settings)
                print("Database setup complete")
            elif args.command == "load-data":
                load_data(store, args.directory)
                print("Official training transactions and daily labels loaded")
            elif args.command == "fit":
                artifact = fit(store.training_rows(), settings.version)
                store.save_artifact(artifact)
                print(
                    json.dumps(
                        {
                            "version": artifact.version,
                            "checksum": artifact.checksum,
                            "features": len(artifact.feature_names),
                            "training_rows": artifact.training_rows,
                            "unique_training_rows": artifact.unique_training_rows,
                        }
                    )
                )
            elif args.command == "feast-apply":
                from .feature_store import Features

                Features(dsn, store.artifact(settings.version), initialize=True)
                from .detection_features import DetectionFeatures

                DetectionFeatures(store, settings.version, initialize=True)
                store.secure_feature_tables()
                print("Feast registry and stores initialized")
            elif args.command == "status":
                print(json.dumps(store.status(settings.version), default=str, indent=2))
            elif args.command == "snapshot":
                with store.connection() as conn:
                    conn.execute(
                        "insert into pipeline.debezium_signal(id,type,data) "
                        "values (%s,'execute-snapshot',%s)",
                        (
                            str(uuid.uuid4()),
                            json.dumps(
                                {
                                    "type": "incremental",
                                    "data-collections": [
                                        "public.training_transactions",
                                        "public.training_labels",
                                    ],
                                }
                            ),
                        ),
                    )
                print(
                    "Incremental snapshot requested; existing processed versions remain idempotent"
                )
        finally:
            store.close()
        return 0
    except Exception as exc:
        # Connection failures and rejected SQL can include confidential data. Show only safe codes.
        message = str(exc) if isinstance(exc, UserError) else type(exc).__name__
        print(f"Operation failed: {message}", file=sys.stderr)
        return 1
