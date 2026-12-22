"""Operator insights served from the AI engine's stored results (read-only, no database).

Everything here reads ``artifacts/`` written by ``technocraft_backend.ml`` (see
``ml/pipeline/export_insights.py``); nothing queries or changes PostgreSQL, Kafka or Feast.

* ``anomaly_xai``  full explainability of an anomaly episode, day by day: exact Shapley values
                   of the score, normal ranges, expected-value breakdown, decision trace.
* ``triage``       "what first": incidents grouped (network vs merchant) and strictly ranked,
                   replayable at any ``as_of`` date with data up to that date only.
* ``network``      network-wide incidents (same channel, same hours, many merchants).
* ``brief``        grounded one-page health brief of a merchant.
* ``forecast``     7-day look-ahead with uncertainty, drivers and backtest.
* ``model_lab``    model card: benchmark, validation, ablations, cleaning, detector importance.
"""

from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from pathlib import Path

import pandas as pd

from . import anomaly_results, live_results
from .ml import config as ml_config

TARGETS = {"n_tx": "transactions", "amt_acc": "accepted value (DZD)"}


class InsightUnavailable(Exception):
    """A stored insight has not been produced yet (message says how to produce it)."""


def _artifacts() -> Path:
    return Path(ml_config.ARTIFACT_DIR)


def _mtime(path: Path) -> int:
    return path.stat().st_mtime_ns if path.is_file() else 0


@lru_cache(maxsize=16)
def _read_json(path: str, _mtime: int):
    return json.loads(Path(path).read_text()) if _mtime else None


def _json(name: str):
    live = live_results.current.get()
    if live and name == anomaly_results.INCIDENTS_FILE:
        return live.insight("systemic")
    path = _artifacts() / name
    return _read_json(str(path), _mtime(path))


def _insight(name: str):
    live = live_results.current.get()
    if live:
        kind = name.removesuffix(".json")
        if kind.startswith("forecast_"):
            record = live.forecast_record(kind.removeprefix("forecast_"))
            return record["payload"] if record else None
        return live.insight(kind)
    return _json(f"insights/{name}")


@lru_cache(maxsize=2)
def _read_scores(path: str, _mtime: int) -> pd.DataFrame:
    scores = pd.read_csv(path, dtype={"merchant_id": str, "date_str": str})
    scores["date"] = pd.to_datetime(scores["date"])
    return scores


def scores() -> pd.DataFrame:
    if live := live_results.current.get():
        return live.scores
    path = _artifacts() / anomaly_results.SCORES_FILE
    if not path.is_file():
        raise anomaly_results.ResultsUnavailable(str(path))
    return _read_scores(str(path), _mtime(path))


def _num(value, digits: int = 2):
    if value is None or pd.isna(value):
        return None
    return round(float(value), digits)


@lru_cache(maxsize=2)
def _facts_for(_mtime: int) -> dict:
    """Grounded facts (impact, headline) of every flagged merchant-day, rendered by the engine."""
    from .ml.pipeline.explain import build_facts, render

    out = {}
    for _, row in scores()[lambda d: d.is_anomaly == 1].iterrows():
        facts = build_facts(row, pd.DataFrame(), None, None)
        facts["text_en"] = render(facts, "en")
        out[(row["merchant_id"], row["date_str"])] = facts
    return out


def facts() -> dict:
    if live := live_results.current.get():
        return live.facts
    return _facts_for(_mtime(_artifacts() / anomaly_results.SCORES_FILE))


def meta() -> dict:
    if live := live_results.current.get():
        lab = live.insight("model_lab") or {}
        return {
            "built_at": live.run["completed_at"] if live.run else None,
            "source": "database",
            "shap_available": bool(lab.get("shap_available")),
            "forecast_targets": [t for t in ("n_tx", "amt_acc") if live.forecast_record(t)],
            "xai_available": live.insight("xai") is not None,
        }
    data = _insight("meta.json") or {}
    return {
        "built_at": data.get("built_at"),
        "source": data.get("source"),
        "shap_available": bool(data.get("shap_available")),
        "forecast_targets": data.get("forecast_targets", []),
        "xai_available": _insight("xai.json") is not None,
    }


# ---------------------------------------------------------------- explainability
def anomaly_xai(
    anomaly_id: str,
    merchant_id: str | None = None,
    start: date | None = None,
    end: date | None = None,
) -> dict | None:
    """Engine explainability per day of an anomaly.

    Live detection (``detection_results``) numbers its episodes independently of the stored
    engine run, so when the caller passes the anomaly's merchant and period the days are
    looked up by merchant and date; otherwise by the stored run's episode id (EP-....).
    """
    if live := live_results.current.get():
        match = live.episodes.get(anomaly_id)
        if match is None:
            return None
        xai = live.insight("xai")
        if xai is None:
            raise InsightUnavailable("Detailed explanations are pending for this detection run.")
        lab = live.insight("model_lab") or {}
        merchant = match["payload"]["merchant_id"]
        days = live.scores[live.scores.episode_id == anomaly_id].sort_values("date_str")
        peak = days.loc[days.anomaly_score.idxmax(), "date_str"] if len(days) else None
        return {
            "anomaly_id": anomaly_id,
            "merchant_id": merchant,
            "peak_date": peak,
            "thresholds": lab.get("thresholds"),
            "shap_available": lab.get("shap_available", False),
            "days": [
                {
                    "date": row.date_str,
                    "engine_score": _num(row.anomaly_score, 1),
                    "engine_signal": row.signal,
                    "official_type": match["payload"]["anomaly_type"],
                    "criticality": str(row.criticality).lower(),
                    "flag_reason": getattr(row, "flag_reason", None),
                    "xai": xai.get(f"{merchant}|{row.date_str}"),
                }
                for row in days.itertuples()
            ],
        }
    xai = _insight("xai.json")
    if xai is None:
        raise InsightUnavailable(
            "Explainability details have not been exported yet: run "
            "`python -m technocraft_backend.ml.pipeline.export_insights` in backend/."
        )
    lab = _insight("model_lab.json") or {}
    if merchant_id and start and end:
        s = scores()
        days = s[
            (s.merchant_id == merchant_id)
            & (s.date_str >= start.isoformat())
            & (s.date_str <= end.isoformat())
        ].sort_values("date_str")
        if days.empty:
            return None
        flagged = days[days.is_anomaly == 1]
        episodes = anomaly_results.load().episodes.set_index("episode_id")
        stored = flagged.episode_id.dropna()
        if len(stored) and stored.mode().iloc[0] in episodes.index:
            peak_date = episodes.loc[
                stored.mode().iloc[0], "peak_date"
            ]  # same peak as the stored run
        else:
            pool = flagged if len(flagged) else days
            peak_date = pool.sort_values(
                ["anomaly_score", "date_str"], ascending=[False, True]
            ).iloc[0]["date_str"]
    else:
        results = anomaly_results.load()
        match = results.episodes[results.episodes["episode_id"] == anomaly_id]
        if match.empty:
            return None
        ep = match.iloc[0]
        merchant_id, peak_date = ep["merchant_id"], ep["peak_date"]
        days = results.days[results.days["episode_id"] == anomaly_id].sort_values("date_str")
    return {
        "anomaly_id": anomaly_id,
        "merchant_id": merchant_id,
        "peak_date": peak_date,
        "thresholds": lab.get("thresholds"),
        "shap_available": bool(lab.get("shap_available")),
        "days": [
            {
                "date": row["date_str"],
                "engine_score": _num(row["anomaly_score"], 1),
                "engine_signal": row["signal"],
                "official_type": anomaly_results.SIGNAL_TO_TYPE.get(
                    row["signal"], "ATYPICAL_SURGE"
                ),
                "criticality": str(row["criticality"]).lower(),
                "flag_reason": row.get("flag_reason")
                if isinstance(row.get("flag_reason"), str)
                else None,
                "xai": xai.get(f"{row['merchant_id']}|{row['date_str']}"),
            }
            for _, row in days.iterrows()
        ],
    }


# ---------------------------------------------------------------- root-cause explainer (SHAP)
def _rootcause() -> dict | None:
    return _insight("rootcause.json")


def _rc_summary(item: dict | None, top: int = 3) -> dict | None:
    """Compact form for lists: verdict, strongest drivers pushing up, first recommendation."""
    if not item:
        return None
    up = [d for d in item["drivers"] if d["phi"] > 0][:top]
    return {
        "verdict": item["verdict"],
        "drivers": [{k: d[k] for k in ("label", "display", "phi", "family")} for d in up],
        "recommendations": item["recommendations"],
    }


def root_cause(
    anomaly_id: str,
    merchant_id: str | None = None,
    start: date | None = None,
    end: date | None = None,
) -> dict | None:
    """Business-level explanation of an anomaly episode (TreeSHAP of the root-cause explainer)."""
    live = live_results.current.get()
    if live:
        if anomaly_id not in live.episodes:
            return None
        # Resolve the episode against its own run, even after a newer run completes.
        merchant_id = start = end = None
    rc = _rootcause()
    if live and rc and rc.get("unavailable"):
        raise InsightUnavailable("Root-cause analysis needs at least five scored merchants.")
    if rc is None and live:
        raise InsightUnavailable("Root-cause analysis is pending for this detection run.")
    if rc is None:
        raise InsightUnavailable(
            "Root-cause explanations are produced by `python -m "
            "technocraft_backend.ml.pipeline.export_rootcause`, then rebuild the backend."
        )
    if merchant_id and start:
        stop = (end or start).isoformat()
        days = [
            d
            for d in rc["days"].values()
            if d["merchant_id"] == merchant_id and start.isoformat() <= d["date"] <= stop
        ]
    else:
        days = [d for d in rc["days"].values() if d.get("episode_id") == anomaly_id]
    days = sorted(days, key=lambda d: d["date"])
    if not days:
        return None
    flagged = [d for d in days if d["flagged"]] or days
    episode = rc["episodes"].get(flagged[0].get("episode_id") or "", None)
    if episode is None:
        from .ml.pipeline.export_rootcause import aggregate

        episode = aggregate(flagged)
    incident_id = next((d["incident_id"] for d in flagged if d.get("incident_id")), None)
    return {
        "anomaly_id": anomaly_id,
        "merchant_id": flagged[0]["merchant_id"],
        "episode": episode,
        "days": {d["date"]: d for d in days},
        "incident": _rc_summary(rc["incidents"].get(incident_id)) if incident_id else None,
        "incident_id": incident_id,
        "model": rc["model"],
        "importance": rc["importance"],
    }


# ---------------------------------------------------------------- triage ("what first")
def _bounds() -> tuple[str, str]:
    s = scores()
    return s["date_str"].min(), s["date_str"].max()


def triage(as_of: date | None = None) -> dict:
    from .ml.extensions.triage import PRIORITY_WEIGHTS, build_incidents

    live = live_results.current.get()
    if live:
        bounds = live.run_bounds()
        if not bounds["first"]:
            raise InsightUnavailable("Waiting for the first completed detection run.")
        first, last = (bounds[key].isoformat() for key in ("first", "last"))
    else:
        first, last = _bounds()
    day = min(max(as_of.isoformat(), first), last) if as_of else last
    systemic = _json(anomaly_results.INCIDENTS_FILE) or []
    rows = live.flagged_through(day) if live else scores()
    incidents = build_incidents(
        rows, facts() if not rows.empty else {}, systemic, pd.Timestamp(day)
    )
    for inc in incidents:
        inc["official_type"] = _incident_type(
            next(iter(inc.get("episodes") or []), ""), inc["signal"]
        )
        inc["anomaly_ids"] = inc.get("episodes", [])
        for key in ("peak_score", "mean_evidence", "impact_dzd"):
            inc[key] = _num(inc.get(key))
        rc = _rootcause() or {}
        explained = (rc.get("incidents") or {}).get(inc["incident_id"]) or next(
            (
                rc.get("episodes", {}).get(e)
                for e in inc.get("episodes", [])
                if e in rc.get("episodes", {})
            ),
            None,
        )
        inc["root_cause_ai"] = _rc_summary(explained)
    counts: dict[str, int] = {}
    for inc in incidents:
        counts[inc["status"]] = counts.get(inc["status"], 0) + 1
    return {
        "as_of": day,
        "first_date": first,
        "last_date": last,
        "weights": PRIORITY_WEIGHTS,
        "formula": (
            "priority = 100 × (0.35·impact + 0.25·urgency + 0.20·confidence"
            " + 0.10·breadth + 0.10·actionability)"
        ),
        "status_counts": counts,
        "incidents": incidents,
    }


# ---------------------------------------------------------------- network incidents
def network() -> dict:
    s = scores()
    flagged = s[s.is_anomaly == 1]
    incidents = []
    for inc in _json(anomaly_results.INCIDENTS_FILE) or []:
        rows = flagged[flagged.incident_id == inc["incident_id"]]
        incidents.append(
            {
                **inc,
                "root_cause_ai": _rc_summary(
                    ((_rootcause() or {}).get("incidents") or {}).get(inc["incident_id"]), 4
                ),
                "flagged_merchants": sorted(rows.merchant_id.unique().tolist()),
                "anomaly_ids": sorted(rows.episode_id.dropna().unique().tolist()),
            }
        )
    per_day = flagged.groupby("date_str").agg(merchants=("merchant_id", "nunique"))
    days = pd.DataFrame(index=sorted(s.date_str.unique())).join(per_day).fillna(0)
    lab = _insight("model_lab.json") or {}
    return {
        "incidents": incidents,
        "simultaneous": [{"date": d, "merchants": int(r.merchants)} for d, r in days.iterrows()],
        "holidays": lab.get("holidays") or dict(ml_config.HOLIDAYS),
        "merchants_total": int(s.merchant_id.nunique()),
    }


# ---------------------------------------------------------------- merchant brief
def _period(rows: pd.DataFrame) -> dict:
    n_tx = int(rows.n_tx.sum())
    accepted = int(rows.n_acc.sum())
    value = float(rows.amt_acc.fillna(0).sum())
    return {
        "transactions": n_tx,
        "accepted": accepted,
        "value": round(value, 2),
        "avg_ticket": round(value / accepted, 2) if accepted else None,
        "rejection_rate": round(float(rows.n_dec.sum()) / n_tx, 4) if n_tx else None,
        "days": int(len(rows)),
    }


def _incident_type(episode_id: str, signal: str) -> str:
    """Predicted type of a served incident; the signal's type if the incident is unknown."""
    if live := live_results.current.get():
        entry = live.episodes.get(episode_id)
        return (
            entry["payload"]["anomaly_type"]
            if entry
            else anomaly_results.SIGNAL_TO_TYPE.get(signal, "ATYPICAL_SURGE")
        )
    try:
        typed = anomaly_results.load().episodes.set_index("episode_id").anomaly_type
    except anomaly_results.ResultsUnavailable:
        typed = {}
    return typed.get(episode_id) or anomaly_results.SIGNAL_TO_TYPE.get(signal, "ATYPICAL_SURGE")


def brief(merchant_id: str, days: int = 28) -> dict | None:
    s = scores()
    mine = s[s.merchant_id == merchant_id].sort_values("date")
    if mine.empty:
        return None
    end = mine.date.max()
    start = end - pd.Timedelta(days=days - 1)
    cur = mine[mine.date >= start]
    prev = mine[(mine.date < start) & (mine.date >= start - pd.Timedelta(days=days))]
    k_cur, k_prev = _period(cur), (_period(prev) if len(prev) else None)

    def delta(key):
        if not k_prev or not k_prev.get(key) or k_cur.get(key) is None:
            return None
        return round(k_cur[key] / k_prev[key] - 1, 4)

    all_facts = facts()
    episodes = []
    for ep_id, g in cur[cur.is_anomaly == 1].groupby("episode_id"):
        worst = g.loc[g.anomaly_score.idxmax()]
        f = all_facts.get((merchant_id, worst.date_str), {})
        episodes.append(
            {
                "anomaly_id": ep_id,
                "start": g.date_str.min(),
                "end": g.date_str.max(),
                "days": int(len(g)),
                "official_type": _incident_type(ep_id, worst.signal),
                "engine_signal": worst.signal,
                "criticality": str(worst.criticality).lower(),
                "score": round(float(g.anomaly_score.max()) / 100, 4),
                "impact_dzd": round(
                    sum(
                        all_facts.get((merchant_id, d), {}).get("impact_dzd", 0) or 0
                        for d in g.date_str
                    ),
                    0,
                ),
                "summary": (f.get("text_en") or {}).get("headline"),
                "network_incident": worst.incident_id
                if isinstance(worst.incident_id, str)
                else None,
            }
        )
    episodes.sort(key=lambda e: e["start"])
    health_now = _num(cur.health.iloc[-1], 1) if "health" in cur and len(cur) else None
    health_start = _num(cur.health.iloc[0], 1) if "health" in cur and len(cur) else None
    own = [e for e in episodes if not e["network_incident"]]
    network_eps = [e for e in episodes if e["network_incident"]]
    if health_now is not None and health_now >= 80 and not own:
        rating = "Stable"
    elif health_now is not None and health_now >= 50:
        rating = "Under watch"
    else:
        rating = "Action needed"
    outlook = None
    fc = _insight("forecast_n_tx.json")
    if fc:
        pts = [p for p in fc.get("merchants", []) if p.get("merchant_id") == merchant_id]
        if pts:
            outlook = {
                "start": pts[0]["date"],
                "end": pts[-1]["date"],
                "p50": round(sum(p["p50"] for p in pts)),
                "p10": round(sum(p["p10"] for p in pts)),
                "p90": round(sum(p["p90"] for p in pts)),
                "alerts": [{"date": p["date"], "alert": p["alert"]} for p in pts if p.get("alert")],
            }
    follow_up = []
    if own:
        follow_up.append(f"Review the {len(own)} merchant-specific episode(s) with the merchant.")
    if network_eps:
        follow_up.append(
            f"{len(network_eps)} episode(s) came from a network incident: "
            "no merchant-side action needed."
        )
    if not episodes:
        follow_up.append("None: routine monitoring.")
    return {
        "merchant_id": merchant_id,
        "category": mine.merchant_category.iloc[0],
        "start": start.strftime("%Y-%m-%d"),
        "end": end.strftime("%Y-%m-%d"),
        "rating": rating,
        "health": health_now,
        "health_start": health_start,
        "current": k_cur,
        "previous": k_prev,
        "delta": {
            k: delta(k)
            for k in ("transactions", "accepted", "value", "avg_ticket", "rejection_rate")
        },
        "episodes": episodes,
        "outlook": outlook,
        "follow_up": follow_up,
        "daily": [
            {
                "date": r.date_str,
                "transactions": int(r.n_tx),
                "expected": _num(r.exp_n_tx, 1),
                "health": _num(r.health, 1),
                "flagged": int(r.is_anomaly),
            }
            for r in cur.itertuples()
        ],
    }


# ---------------------------------------------------------------- forecast
def _shap_items(shap: dict | None, labels: dict) -> list[dict] | None:
    if not shap:
        return None
    import math

    items = [
        {
            "feature": k,
            "label": labels.get(k, k),
            "value": (shap.get("features") or {}).get(k),
            "phi": v,
            "effect_pct": round((math.exp(v) - 1) * 100, 1),
        }
        for k, v in (shap.get("values") or {}).items()
    ]
    return sorted(items, key=lambda x: -abs(x["phi"]))


def _forecast_selection(target: str) -> dict | None:
    """Benchmark leaderboard that chose the served forecaster (artifacts/model_selection.json)."""
    sel = (_json(anomaly_results.SELECTION_FILE) or {}).get("forecast")
    if not sel:
        return None
    members = sel.get("members", [])
    chosen = " + ".join(members)
    board = []
    for name, v in (sel.get("generalisation") or {}).items():
        board.append(
            {
                "name": name,
                "selected": name == chosen,
                "family": "ensemble" if "+" in name else None,
                "wape_test": v.get(f"{target}_cv_test"),
                "wape_train": v.get(f"{target}_cv_train"),
                "wape_unseen": v.get(f"{target}_unseen_merchants"),
                "origin_std": v.get(f"{target}_origin_std"),
                "coverage80": v.get(f"{target}_test_cov80"),
                "skill": v.get("train_skill"),
            }
        )
    board.sort(key=lambda b: (b["skill"] is None, b["skill"]))
    for i, b in enumerate(board, 1):
        b["rank"] = i
    return {
        "members": members,
        "rule": sel.get("rule"),
        "selected_by": sel.get("selected_by"),
        "attribution": sel.get("attribution"),
        "leaderboard": board,
    }


def _wape(y: pd.Series, p: pd.Series) -> float | None:
    total = float(y.sum())
    return round(float((y - p).abs().sum()) / total, 4) if total > 0 else None


def _horizon_diagnostics(bt: pd.DataFrame, margin: float) -> list[dict]:
    """Out-of-sample accuracy per forecast horizon (test folds, normal days only)."""
    if bt.empty or "fold" not in bt:
        return []
    t = bt[(bt.fold == "test") & (bt.is_anomaly == 0)].dropna(subset=["actual"])
    out = []
    for h, g in t.groupby("h"):
        inside = (g.actual >= g.p10 - margin) & (g.actual <= g.p90 + margin)
        out.append(
            {
                "h": int(h),
                "wape_model": _wape(g.actual, g.p50),
                "wape_naive": _wape(g.actual, g.naive) if "naive" in g else None,
                "coverage80": round(float(inside.mean()), 4),
                "points": int(len(g)),
            }
        )
    return out


def _latest_per_date(rows: pd.DataFrame) -> pd.DataFrame:
    """Test-fold forecasts, one per date: the most recent origin (shortest horizon) wins."""
    return (
        rows.sort_values(["date", "origin"])
        .drop_duplicates("date", keep="last")
        .sort_values("date")
    )


def _member_cols(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if c.startswith("m__")]


def forecast(target: str = "n_tx", merchant_id: str | None = None) -> dict:
    live = live_results.current.get()
    record = live.forecast_record(target) if live else None
    fc = record["payload"] if record else None
    if not live:
        fc = _insight(f"forecast_{target}.json")
    if live and fc is None:
        raise InsightUnavailable("Waiting for the first forecast from a completed detection run.")
    if fc is None:
        raise InsightUnavailable(
            "Forecasts are produced by the AI engine (needs the ML extras): "
            "`cd backend && uv run --with-requirements requirements-ml.txt "
            "python -m technocraft_backend.ml.pipeline.forecast_only`, "
            "then rebuild the backend."
        )
    if record:
        origin = live_results.LiveResults(
            live.db, {"id": record["run_id"], "cutoff": None}, pinned=True
        )
        last = origin.run_bounds()["last"]
        hist = (
            origin.scoped_scores(
                start=(last - pd.Timedelta(days=27)).isoformat(),
                end=last.isoformat(),
                merchant=merchant_id,
            )
            if last
            else origin.scoped_scores(merchant=merchant_id)
        )
    else:
        s = scores()
        last = s.date.max()
        hist = s[s.date > last - pd.Timedelta(days=28)]
    labels = fc.get("feature_labels", {})
    metrics = fc.get("metrics") or {}
    margin = float(metrics.get("conformal_margin") or 0.0)
    bt_all = pd.DataFrame(fc.get("backtest_merchants") or [])
    scope_metrics = None
    merchants_fc = pd.DataFrame(fc.get("merchants") or [])
    if merchant_id:
        hist = hist[hist.merchant_id == merchant_id]
        history = [
            {
                "date": r.date_str,
                "actual": _num(getattr(r, target), 1),
                "flagged": int(r.is_anomaly),
            }
            for r in hist.sort_values("date").itertuples()
        ]
        points = [
            {
                **{k: p.get(k) for k in ("date", "p10", "p50", "p90", "alert", "level")},
                "members": p.get("members") or {},
                "drivers": _shap_items(p.get("shap"), labels),
            }
            for p in fc["merchants"]
            if p["merchant_id"] == merchant_id
        ]
        bt = bt_all[bt_all.merchant_id == merchant_id] if len(bt_all) else bt_all
        if len(bt) and "fold" in bt:
            own = bt[(bt.fold == "test") & (bt.is_anomaly == 0)].dropna(subset=["actual"])
            if len(own):
                inside = (own.actual >= own.p10 - margin) & (own.actual <= own.p90 + margin)
                scope_metrics = {
                    "wape_model": _wape(own.actual, own.p50),
                    "wape_naive": _wape(own.actual, own.naive),
                    "coverage80": round(float(inside.mean()), 4),
                    "points": int(len(own)),
                }
            bt = _latest_per_date(bt[bt.fold == "test"])
            bt = bt.assign(p10=(bt.p10 - margin).clip(lower=0), p90=bt.p90 + margin)
    else:
        g = (
            hist.groupby("date_str")
            .agg(actual=(target, "sum"), flagged=("is_anomaly", "sum"))
            .reset_index()
        )
        history = [
            {"date": r.date_str, "actual": _num(r.actual, 1), "flagged": int(r.flagged)}
            for r in g.itertuples()
        ]
        member_sums: dict[str, dict[str, float]] = {}
        if len(merchants_fc) and "members" in merchants_fc:
            expanded = pd.DataFrame(list(merchants_fc["members"].fillna({}).map(dict)))
            expanded["date"] = merchants_fc["date"].to_numpy()
            member_sums = expanded.groupby("date").sum(numeric_only=True).to_dict("index")
        points = [
            {
                **{k: p.get(k) for k in ("date", "p10", "p50", "p90")},
                "members": {k: round(v, 2) for k, v in member_sums.get(p["date"], {}).items()},
            }
            for p in fc["network"]
        ]
        bt = pd.DataFrame()
        if len(bt_all) and "fold" in bt_all:
            t = bt_all[bt_all.fold == "test"]
            num = ["p10", "p50", "p90", "actual", "naive", *_member_cols(t)]
            net = t.groupby(["origin", "date"])[num].sum().reset_index()
            # a sum of quantiles overstates the band of a sum: use the root-sum-of-squares spread
            spread = (
                t.assign(lo=(t.p50 - t.p10 + margin) ** 2, hi=(t.p90 - t.p50 + margin) ** 2)
                .groupby(["origin", "date"])[["lo", "hi"]]
                .sum()
                .pow(0.5)
                .reset_index()
            )
            net = net.merge(spread, on=["origin", "date"])
            net = net.assign(p10=(net.p50 - net.lo).clip(lower=0), p90=net.p50 + net.hi)
            net["h"] = (pd.to_datetime(net.date) - pd.to_datetime(net.origin)).dt.days
            bt = _latest_per_date(net.drop(columns=["lo", "hi"]))
    # same weekday one week earlier: each forecast day reads as "more / less than last week"
    seen = {h["date"]: h["actual"] for h in history}
    for p in points:
        prev = (pd.Timestamp(p["date"]) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
        p["last_week"] = seen.get(prev)
    backtest = [
        {
            "date": r["date"],
            "origin": r["origin"],
            "h": int(r["h"]) if "h" in r and pd.notna(r["h"]) else None,
            "actual": _num(r["actual"], 2),
            "p10": _num(r["p10"], 2),
            "p50": _num(r["p50"], 2),
            "p90": _num(r["p90"], 2),
            "naive": _num(r.get("naive"), 2),
            "members": {
                c[3:]: _num(r[c], 2) for c in _member_cols(bt) if c != "m__lightgbm_quantile"
            },
        }
        for r in (bt.to_dict("records") if len(bt) else [])
    ]
    alerts = (
        [
            {
                "merchant_id": p["merchant_id"],
                "date": p["date"],
                "alert": p["alert"],
                "p50": p.get("p50"),
                "level": p.get("level"),
            }
            for p in fc["merchants"]
            if p.get("alert")
        ]
        if target == "n_tx"
        else []
    )
    return {
        "target": target,
        "target_label": TARGETS.get(target, target),
        "merchant_id": merchant_id,
        "origin": fc.get("origin"),
        "members": fc.get("members"),
        "metrics": metrics,
        "importance": fc.get("importance"),
        "history": history,
        "forecast": points,
        "backtest": backtest,
        "horizon": _horizon_diagnostics(bt_all, margin) if len(bt_all) else [],
        "selection": None if live else _forecast_selection(target),
        "generated_at": record["published_at"] if record else None,
        "stale": bool(record and live and record["run_id"] != live.run_id),
        "scope_metrics": scope_metrics,
        "alerts": alerts,
    }


def forecast_status() -> dict:
    m = meta()
    return {
        "available": bool(m["forecast_targets"]),
        "targets": m["forecast_targets"],
        "built_at": m["built_at"],
    }


# ---------------------------------------------------------------- model lab
def model_lab() -> dict:
    return {
        "lab": _insight("model_lab.json"),
        "evaluation": _json("evaluation.json"),
        "holdout": _json("holdout_evaluation.json"),
        "selection": _json(anomaly_results.SELECTION_FILE),
        "cleaning": _json("cleaning_report.json"),
        "insights": meta(),
        "card": (
            live_results.detection_results.model_card(live.db.session, live.db.version)
            if (live := live_results.current.get())
            else anomaly_results.model_card()
        ),
    }
