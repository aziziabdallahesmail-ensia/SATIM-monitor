"""Model-compatible input snapshots. No model parameters or formulas live here."""

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from psycopg.types.json import Jsonb

from .config import UserError
from .preprocessing import RAW_FIELDS

CONTRACT = "merchant-day-v1"
# Date/time transport fields are ISO strings, reconstructed before inference.
DAY_INTS = "n_tx n_acc n_dec n_can n_ref n_cards active_hours max_gap_h age_days dow".split()
DAY_FLOATS = "amt_acc amt_max amt_dec amt_can ticket_median amt_trim".split() + [
    f"{prefix}_{i}" for prefix in ("ch", "chdec") for i in range(6)
]
DAY_STRINGS = "merchant_id date merchant_category onboard_date date_str holiday split".split()
DAY_TYPES = (
    dict.fromkeys(DAY_INTS, "int64")
    | dict.fromkeys(DAY_FLOATS, "float64")
    | {**dict.fromkeys(DAY_STRINGS, "object"), "is_weekend": "bool"}
)
DAY_TYPES["dow"] = "int32"  # pandas' calendar accessor dtype in the locked environment
TX_TYPES = {
    **dict.fromkeys(
        "merchant_id date ts merchant_category transaction_status "
        "payment_channel split tx_id".split(),
        "object",
    ),
    "amount": "float64",
    "amount_valid": "bool",
    "hour": "int64",
    "amount_sign_fixed": "bool",
}


def json_safe(value):
    """Strict JSON; preserve legitimate missing values as null, never impute them."""
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [json_safe(v) for v in value]
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if value is None or pd.isna(value):
        return None
    if isinstance(value, np.generic):
        return value.item()
    return value


def digest(value):
    return hashlib.sha256(json.dumps(json_safe(value), sort_keys=True).encode()).hexdigest()


def completed_day(now=None, grace_seconds=300):
    local = (now or datetime.now(UTC)).astimezone(ZoneInfo("Africa/Algiers"))
    return (local - timedelta(seconds=grace_seconds)).date() - timedelta(days=1)


def code_signature():
    root = Path(__file__).parent
    files = sorted((root / "ml").rglob("*.py")) + sorted(root.glob("detection*.py"))
    files += [root.parents[1] / "uv.lock", root.parents[1] / "artifacts/model_selection.json"]
    return digest(
        {
            str(p.relative_to(root.parents[1])): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in files
            if p.is_file()
        }
    )


def source_snapshot(store, version):
    """Consistent CDC-visible sources and immutable training reference, no long ML transaction."""
    with store.connection() as conn:
        conn.execute("set transaction isolation level repeatable read")
        # Upgrade existing installations using their durable, already processed source ledger.
        inserted = conn.execute(
            "insert into pipeline.detection_receipts(version,source_id) "
            "select version,source_id from pipeline.transaction_results where version=%s "
            "on conflict do nothing returning source_id",
            (version,),
        ).fetchall()
        conn.execute(
            "insert into pipeline.detection_revisions(version) values (%s) on conflict do nothing",
            (version,),
        )
        if inserted:
            conn.execute(
                "update pipeline.detection_revisions set revision=revision+1 where version=%s",
                (version,),
            )
        revision = conn.execute(
            "select revision from pipeline.detection_revisions where version=%s", (version,)
        ).fetchone()["revision"]
        rows = conn.execute(
            "select t.* from public.training_transactions t join pipeline.detection_receipts r "
            "on r.source_id=t.id and r.version=%s order by t.id",
            (version,),
        ).fetchall()
        if rows and "masked_pan" not in rows[0]:
            raise UserError("Model card-count input is unavailable in the source schema")
        pending = conn.execute(
            "select count(*) as n from public.training_transactions t where not exists "
            "(select 1 from pipeline.detection_receipts r where r.source_id=t.id and r.version=%s)",
            (version,),
        ).fetchone()["n"]
        ref = conn.execute(
            "select * from pipeline.detection_references where version=%s", (version,)
        ).fetchone()
        if ref is None:
            labels_pending = conn.execute(
                "select count(*) as n from public.training_labels t where not exists "
                "(select 1 from pipeline.labels l where "
                "l.merchant_id=t.merchant_id and l.date=t.date)"
            ).fetchone()["n"]
            if pending or labels_pending:
                return None
            training = [r for r in rows if r["source_split"] == "train"]
            labels = conn.execute(
                "select merchant_id,date,is_anomaly,anomaly_type "
                "from public.training_labels order by merchant_id,date"
            ).fetchall()
            if not training or not labels:
                raise UserError("Detection needs a training reference and labels")
            cutoff = max(r["transaction_date"].date() for r in training if r["transaction_date"])
            checksum = digest(
                {
                    "transactions": [{k: str(r.get(k)) for k in RAW_FIELDS} for r in training],
                    "labels": [{k: str(v) for k, v in r.items()} for r in labels],
                }
            )
            conn.execute(
                "insert into "
                "pipeline.detection_references(version,cutoff,source_ids,labels,checksum) "
                "values (%s,%s,%s,%s,%s)",
                (
                    version,
                    cutoff,
                    [r["id"] for r in training],
                    Jsonb(
                        [{k: str(v) if k == "date" else v for k, v in r.items()} for r in labels]
                    ),
                    checksum,
                ),
            )
            ref = conn.execute(
                "select * from pipeline.detection_references where version=%s", (version,)
            ).fetchone()
        original_ids = set(ref["source_ids"])
        training = [r for r in rows if r["id"] in original_ids]
        actual_checksum = digest(
            {
                "transactions": [{k: str(r.get(k)) for k in RAW_FIELDS} for r in training],
                "labels": [{k: str(v) for k, v in r.items()} for r in ref["labels"]],
            }
        )
        if actual_checksum != ref["checksum"]:
            raise UserError(
                "The fixed training reference changed; explicit reference review required"
            )
        ref["source_mutation"] = conn.execute(
            "select revision from pipeline.source_mutations where id"
        ).fetchone()["revision"]
    return rows, ref, revision


def prepare(rows, reference, cutoff):
    """Invoke the existing cleaner/aggregator, then discard private card intermediates."""
    from .ml.pipeline.cleaning import clean_transactions
    from .ml.pipeline.features import daily_table

    train_ids = set(reference["source_ids"])
    groups = {"train": [], "live": []}
    coverage = []
    for row in rows:
        day = row["transaction_date"].date() if row["transaction_date"] else None
        state = "pending"
        if row["source_split"] == "test":
            state = "evaluation_only"
        elif row["id"] not in train_ids and (
            row["source_split"] == "train" or (day and day <= reference["cutoff"])
        ):
            state = "reference_update_required"
        elif day and day > cutoff:
            state = "awaiting_day_close"
        else:
            groups["train" if row["id"] in train_ids else "live"].append(row)
        coverage.append(
            {"source_id": row["id"], "merchant_id": row["merchant_id"], "day": day, "state": state}
        )
    frames, reports, retained = [], [], set()
    for split, group in groups.items():
        if not group:
            continue
        raw = pd.DataFrame([{k: r.get(k) for k in RAW_FIELDS} for r in group]).replace(
            {None: np.nan}
        )
        raw["amount"] = pd.to_numeric(raw.amount, errors="raise").astype(float)
        frame, report = clean_transactions(raw, split, source_ids=[r["id"] for r in group])
        retained.update(frame.source_id.tolist())
        frame["split"] = "train" if split == "train" else "test"  # unchanged model vocabulary
        frames.append(frame)
        reports.append(report.to_dict())
    if not frames or frames[0].empty:
        raise UserError("No usable training transactions")
    tx = pd.concat(frames, ignore_index=True)
    for row in coverage:
        if row["state"] == "pending":
            row["state"] = "evaluated" if row["source_id"] in retained else "excluded_model_input"
    days = daily_table(tx, end_date=cutoff)
    labels = pd.DataFrame(
        reference["labels"], columns=["merchant_id", "date", "is_anomaly", "anomaly_type"]
    )
    labels["date"] = pd.to_datetime(labels.date)
    # This is the privacy boundary. No token, issuer prefix or PAN is stored in Feast.
    tx = tx[list(TX_TYPES)].copy()
    return tx, days, labels, reports, coverage


def restore(frame, types):
    for key, dtype in types.items():
        if key in ("date", "ts", "onboard_date"):
            frame[key] = pd.to_datetime(frame[key], format="ISO8601")
        elif dtype == "object":
            frame[key] = frame[key].where(frame[key].notna(), np.nan).astype(object)
        else:
            frame[key] = frame[key].astype(dtype)
    return frame[list(types)]
