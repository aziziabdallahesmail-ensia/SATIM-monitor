"""Root-cause explainer: SHAP attributions of every unusual merchant-day over business indicators.

The anomaly engine's score fuses statistical evidence, deep detectors and a network scan; its
own Shapley breakdown (xai.json) is therefore expressed in *detectors*. Operators need the
answer in *business terms* ("transactions fell to 0 while 16 were expected", "rejections rose
on the whole network that day"). This module:

1. builds ~15 interpretable indicators per merchant-day, each relative to the merchant's own
   expected level (from the engine's baseline) or to the network on the same day;
2. fits a LightGBM surrogate that reproduces the engine's 0-100 anomaly score from those
   indicators only (fidelity is measured out of fold, grouped by merchant, and reported);
3. explains every day with score >= the "watch" level with exact TreeSHAP (LightGBM
   ``pred_contrib``): signed contributions in score points that add up to the surrogate score;
4. aggregates the attributions into a root-cause verdict (indicator family) and derives
   recommended actions, each justified by the driver that triggered it.

Writes ``artifacts/insights/rootcause.json``. Only aggregates per merchant-day are used: no
card data, no labels.

    cd backend
    uv run --with-requirements requirements-ml.txt python -m technocraft_backend.ml.pipeline.export_rootcause
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from .. import config
from .export_insights import insights_dir

WATCH = config.THRESHOLD_EXTEND  # days at or above this score are explained

# feature -> (label, family, unit)
FEATURES = {
    "volume_ratio": ("Transactions vs usual", "activity", "ratio"),
    "active_ratio": ("Active hours vs usual", "activity", "ratio"),
    "max_gap_h": ("Longest pause without payments", "activity", "hours"),
    "drift_ratio": ("Last 7 days vs long-term level", "activity", "ratio"),
    "value_ratio": ("Accepted value vs usual", "amounts", "ratio"),
    "ticket_z": ("Average ticket vs usual", "amounts", "z"),
    "rejection_excess": ("Rejection rate vs usual", "quality", "pp"),
    "cancel_excess": ("Cancellations vs usual", "quality", "pp"),
    "refund_excess": ("Refunds vs usual", "quality", "pp"),
    "cards_ratio": ("Share of distinct customers", "activity", "ratio"),
    "net_rejection_excess": ("Network-wide rejections that day", "network", "pp"),
    "net_volume_ratio": ("Network-wide activity that day", "network", "ratio"),
    "holiday": ("Public holiday", "calendar", "flag"),
    "is_weekend": ("Weekend", "calendar", "flag"),
    "age_days": ("Days since the merchant started", "calendar", "days"),
}

FAMILY = {
    "activity": "Merchant activity",
    "amounts": "Payment amounts",
    "quality": "Payment outcomes",
    "network": "Network-side (shared)",
    "calendar": "Calendar / new merchant",
}


def build_features(s: pd.DataFrame) -> pd.DataFrame:
    s = s.copy()
    rate = lambda num, den: np.where(den > 0, num / np.maximum(den, 1), 0.0)
    exp = s.exp_n_tx.fillna(s.n_tx).clip(lower=0)
    f = pd.DataFrame(index=s.index)
    f["volume_ratio"] = np.log2((s.n_tx + 1) / (exp + 1))
    f["active_ratio"] = s.active_ratio.fillna(1.0)
    f["max_gap_h"] = s.max_gap_h.fillna(24).clip(upper=24)
    f["drift_ratio"] = s.drift_ratio.fillna(1.0)
    f["value_ratio"] = np.log2((s.amt_acc.fillna(0) + 1000) / (s.exp_amt_acc.fillna(s.amt_acc.fillna(0)) + 1000))
    f["ticket_z"] = s.z_ticket.fillna(0).clip(-8, 8)
    f["rejection_excess"] = rate(s.n_dec, s.n_tx) - s.exp_dec_rate.fillna(0)
    f["cancel_excess"] = s.can_excess.fillna(0)
    f["refund_excess"] = s.ref_excess.fillna(0)
    f["cards_ratio"] = s.cards_ratio.fillna(1.0)
    day = s.groupby("date_str").agg(n=("n_tx", "sum"), dec=("n_dec", "sum"), exp=("exp_n_tx", "sum"))
    day["rej"] = day.dec / day.n.clip(lower=1)
    base_rej = float(day.rej.median())
    f["net_rejection_excess"] = s.date_str.map(day.rej - base_rej).fillna(0)
    f["net_volume_ratio"] = s.date_str.map(np.log2((day.n + 1) / (day.exp + 1))).fillna(0)
    f["holiday"] = s.holiday.notna().astype(int)
    f["is_weekend"] = s.is_weekend.astype(int)
    f["age_days"] = s.age_days.fillna(365).clip(upper=365)
    return f[list(FEATURES)]


def display(feature: str, row: pd.Series, f: pd.Series) -> str:
    """Human-readable value of an indicator for one merchant-day."""
    v = f[feature]
    if feature == "volume_ratio":
        return f"{int(row.n_tx)} vs ~{row.exp_n_tx:.0f} usual"
    if feature == "value_ratio":
        return f"{row.amt_acc:,.0f} vs ~{row.exp_amt_acc:,.0f} DZD"
    if feature == "ticket_z":
        return f"{row.obs_ticket:,.0f} vs ~{row.exp_ticket:,.0f} DZD"
    if feature == "rejection_excess":
        r = row.n_dec / row.n_tx if row.n_tx else 0
        return f"{r:.0%} vs ~{row.exp_dec_rate:.0%} usual"
    if feature in ("cancel_excess", "refund_excess", "net_rejection_excess"):
        return f"{v * 100:+.1f} pts"
    if feature == "active_ratio":
        return f"{int(row.active_hours)} h with payments"
    if feature == "cards_ratio":
        return f"{v:.0%} of payments"
    if feature == "drift_ratio":
        return f"×{v:.2f}"
    if feature == "net_volume_ratio":
        return f"{(2 ** v - 1) * 100:+.0f}%"
    if feature == "max_gap_h":
        return f"{v:.0f} h"
    if feature in ("holiday", "is_weekend"):
        return "yes" if v else "no"
    return f"{v:.0f}"


def recommendations(drivers: list[dict], row: pd.Series, f: pd.Series, fam: str) -> list[dict]:
    """Actions justified by drivers that push the score up AND point the right way (most important first)."""
    strongest = max((d["phi"] for d in drivers), default=0.0)
    top = {d["feature"]: d for d in drivers if d["phi"] >= max(3.0, 0.1 * strongest)}
    order = [d["feature"] for d in drivers]
    recs: list[tuple[int, dict]] = []

    def add(action, owner, feature, condition):
        d = top.get(feature)
        if d and condition and not any(r["action"] == action for _, r in recs):
            why = f"{d['label']}: {d['display']} (+{d['phi']:.0f} pts)"
            recs.append((order.index(feature), {"action": action, "owner": owner, "because": why}))

    channel = row.dec_channel if isinstance(row.dec_channel, str) else "the main channel"
    add("Escalate to the gateway / authorisation team: the problem is shared, not caused by this merchant.",
        "Gateway & Authorization Ops", "net_rejection_excess", f.net_rejection_excess > 0.02)
    add("Check whether the whole network slowed down at the same time (switch or bank-side outage).",
        "Gateway & Authorization Ops", "net_volume_ratio", f.net_volume_ratio < -0.3)
    add("Call the merchant: planned closure or technical outage?", "Terminal & Connectivity Ops",
        "volume_ratio", f.volume_ratio < -0.7)
    add("Check the terminal's last connection: no payment for many hours.", "Terminal & Connectivity Ops",
        "max_gap_h", f.max_gap_h >= 6)
    add("Check the terminal's last connection: no payment for many hours.", "Terminal & Connectivity Ops",
        "active_ratio", f.active_ratio < -0.5)
    add("Schedule a relationship review: activity has been sliding for days.", "Merchant Relations",
        "drift_ratio", f.drift_ratio < 0.8)
    add("Confirm the reason for the surge with the merchant (promotion, event) and check capacity.",
        "Capacity & Merchant Relations", "volume_ratio", f.volume_ratio > 0.7)
    add("Verify the large orders with the merchant (ticket size well above usual).", "Merchant Relations",
        "ticket_z", f.ticket_z > 2)
    add("Verify the large orders with the merchant (accepted value well above usual).", "Merchant Relations",
        "value_ratio", f.value_ratio > 0.7)
    if fam != "network":
        add(f"Check authorisation responses on {channel} for this merchant.", "Gateway & Authorization Ops",
            "rejection_excess", f.rejection_excess > 0.03)
    else:
        add(f"Confirm on {channel} that this merchant's rejections follow the network pattern.",
            "Gateway & Authorization Ops", "rejection_excess", f.rejection_excess > 0.03)
    add("Review cancellations with the merchant (process or checkout issue?).", "Merchant Support",
        "cancel_excess", f.cancel_excess > 0.02)
    add("Review refunds with the merchant (product or service complaints?).", "Merchant Relations",
        "refund_excess", f.refund_excess > 0.02)
    # a shared (network-side) cause is escalated first; otherwise strongest driver first
    first = (lambda r: 0 if fam == "network" and r["owner"].startswith("Gateway") and "shared" in r["action"] else 1)
    out = [r for _, r in sorted(recs, key=lambda t: (first(t[1]), t[0]))][:3]
    if not out:
        out = [{"action": "Monitor: no single indicator dominates; recheck tomorrow.", "owner": "Monitoring Analyst",
                "because": "Several small deviations add up."}]
    return out


def _verdict(drivers: list[dict], incident) -> dict:
    pos = {}
    for d in drivers:
        if d["phi"] > 0:
            pos[d["family"]] = pos.get(d["family"], 0.0) + d["phi"]
    total = sum(pos.values()) or 1.0
    shares = {k: round(v / total, 3) for k, v in sorted(pos.items(), key=lambda kv: -kv[1])}
    fam = next(iter(shares), "activity")
    if isinstance(incident, str) and shares.get("network", 0) >= 0.25:
        fam = "network"
    share = shares.get(fam, 0)
    confidence = "High" if share >= 0.6 else "Medium" if share >= 0.4 else "Low"
    if fam == "network" and isinstance(incident, str):
        confidence = "High"  # confirmed independently by the network scan (systemic incident)
    return {"family": fam, "label": FAMILY[fam], "share": round(share, 3), "confidence": confidence, "shares": shares}


def _family(name: str, f: pd.Series) -> str:
    # less accepted value is a consequence of less activity; only MORE value is an amount problem
    if name == "value_ratio" and f.value_ratio < 0:
        return "activity"
    return FEATURES[name][1]


def explain_rows(model, s: pd.DataFrame, X: pd.DataFrame, idx) -> dict:
    contrib = model.predict(X.loc[idx], pred_contrib=True)
    out = {}
    for k, i in enumerate(idx):
        row, f, c = s.loc[i], X.loc[i], contrib[k]
        drivers = sorted(
            ({"feature": name, "label": FEATURES[name][0], "family": _family(name, f),
              "display": display(name, row, f), "phi": round(float(c[j]), 2)}
             for j, name in enumerate(FEATURES)),
            key=lambda d: -abs(d["phi"]))
        verdict = _verdict(drivers, row.incident_id)
        out[f"{row.merchant_id}|{row.date_str}"] = {
            "merchant_id": row.merchant_id, "date": row.date_str, "episode_id": row.episode_id if isinstance(row.episode_id, str) else None,
            "incident_id": row.incident_id if isinstance(row.incident_id, str) else None,
            "score": round(float(row.anomaly_score), 1), "flagged": int(row.is_anomaly),
            "base": round(float(c[-1]), 2), "surrogate": round(float(c.sum()), 1),
            "drivers": drivers, "verdict": verdict,
            "recommendations": recommendations(drivers, row, f, verdict["family"]),
        }
    return out


def aggregate(days: list[dict]) -> dict:
    """Mean attribution over several days (episode or network incident)."""
    feats: dict[str, dict] = {}
    for d in days:
        for x in d["drivers"]:
            a = feats.setdefault(x["feature"], {**x, "phi": 0.0})
            a["phi"] += x["phi"] / len(days)
    drivers = sorted(({**v, "phi": round(v["phi"], 2)} for v in feats.values()), key=lambda d: -abs(d["phi"]))
    peak = max(days, key=lambda d: d["score"])
    for d in drivers:  # show the values of the peak day
        d["display"] = next(x["display"] for x in peak["drivers"] if x["feature"] == d["feature"])
    verdict = _verdict(drivers, peak["incident_id"])
    return {"days": len(days), "peak_date": peak["date"], "base": peak["base"], "score": peak["score"],
            "drivers": drivers, "verdict": verdict, "recommendations": peak["recommendations"]}


def build_rootcause(s: pd.DataFrame, *, threshold=None) -> dict:
    threshold = config.THRESHOLD_OPEN if threshold is None else threshold
    X = build_features(s)
    y = s.anomaly_score.astype(float)
    params = dict(objective="regression", n_estimators=600, learning_rate=0.03, num_leaves=15, min_child_samples=10,
                  subsample=0.8, subsample_freq=1, colsample_bytree=0.9, random_state=config.SEED, verbose=-1,
                  deterministic=True, n_jobs=1, force_row_wise=True)
    # fidelity: 5-fold out-of-fold predictions, folds grouped by merchant (no merchant in both sides)
    merchants = np.array(sorted(s.merchant_id.unique()))
    rng = np.random.default_rng(config.SEED)
    fold_of = dict(zip(merchants, rng.permutation(len(merchants)) % 5, strict=True))
    folds = s.merchant_id.map(fold_of).to_numpy()
    oof = np.zeros(len(s))
    for k in range(5):
        m = lgb.LGBMRegressor(**params).fit(X[folds != k], y[folds != k])
        oof[folds == k] = m.predict(X[folds == k])
    hot = y >= WATCH
    fidelity = {
        "r2": round(float(1 - ((y - oof) ** 2).sum() / ((y - y.mean()) ** 2).sum()), 3),
        "mae_points": round(float(np.abs(y - oof).mean()), 2),
        "mae_points_unusual_days": round(float(np.abs(y[hot] - oof[hot]).mean()), 2),
        "flag_agreement": round(float(((oof >= threshold) == (s.is_anomaly == 1)).mean()), 4),
        "protocol": "5-fold out-of-fold, folds grouped by merchant",
    }
    model = lgb.LGBMRegressor(**params).fit(X, y).booster_
    idx = s.index[hot | (s.is_anomaly == 1)]
    days = explain_rows(model, s, X, idx)
    sample = X.sample(min(2000, len(X)), random_state=config.SEED)
    contrib = model.predict(sample, pred_contrib=True)
    importance = sorted(({"feature": f, "label": FEATURES[f][0], "family": FEATURES[f][1],
                          "mean_abs": round(float(np.abs(contrib[:, j]).mean()), 3)} for j, f in enumerate(FEATURES)),
                        key=lambda d: -d["mean_abs"])
    episodes, incidents = {}, {}
    for d in days.values():
        if d["flagged"] and d["episode_id"]:
            episodes.setdefault(d["episode_id"], []).append(d)
        if d["flagged"] and d["incident_id"]:
            incidents.setdefault(d["incident_id"], []).append(d)
    return {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "model": {"type": "LightGBM surrogate of the engine score, exact TreeSHAP (pred_contrib)",
                  "features": {f: {"label": v[0], "family": v[1]} for f, v in FEATURES.items()},
                  "families": FAMILY, "fidelity": fidelity, "watch_threshold": WATCH},
        "importance": importance,
        "days": days,
        "episodes": {k: aggregate(v) for k, v in episodes.items()},
        "incidents": {k: aggregate(v) for k, v in incidents.items()},
    }


def main() -> None:
    scores = pd.read_csv(Path(config.ARTIFACT_DIR) / "merchant_day_scores.csv", dtype={"merchant_id": str, "date_str": str})
    payload = build_rootcause(scores)
    path = insights_dir() / "rootcause.json"
    path.write_text(json.dumps(payload, separators=(",", ":"), default=lambda o: None if isinstance(o, float) and math.isnan(o) else str(o)))
    print(f"wrote {path} ({path.stat().st_size / 1024:.0f} kB)")


if __name__ == "__main__":
    main()
