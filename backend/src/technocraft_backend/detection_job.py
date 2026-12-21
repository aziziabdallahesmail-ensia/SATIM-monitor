"""One fresh process per inference run, isolating the engine's mutable config globals."""

import pickle
import sys
from pathlib import Path

from .anomaly_results import explanation_from_facts
from .anomaly_typing import signal_type, type_incidents
from .detection_inputs import json_safe
from .ml.pipeline.export_activity import build as build_activity
from .ml.pipeline.export_insights import build_model_lab, build_xai


def evaluate(inputs, run_id):
    from .ml.pipeline.run import run_pipeline

    result = run_pipeline(with_forecast=False, verbose=False, inputs=inputs, persist=False)
    lineage = (
        inputs.lineage
        if inputs is not None
        else {
            "training_cutoff": result.daily.loc[result.daily.split == "train", "date_str"].max(),
            "cutoff": result.daily.date_str.max(),
        }
    )
    typed = type_incidents(result.daily[result.daily.is_anomaly == 1])
    episodes = []
    for ep in result.episodes.to_dict("records"):
        days = result.daily[result.daily.episode_id == ep["episode_id"]]
        peak = days.sort_values("anomaly_score").iloc[-1]
        external_id = f"{run_id}:{ep['episode_id']}"
        facts = result.facts[(ep["merchant_id"], peak.date_str)]
        source_split = "train" if ep["start"] <= lineage["training_cutoff"] else "live"
        kind = typed.loc[ep["episode_id"]] if ep["episode_id"] in typed.index else None
        payload = {
            "id": external_id,
            "merchant_id": ep["merchant_id"],
            "period": {"start_date": ep["start"], "end_date": ep["end"]},
            "anomaly_type": signal_type(ep["signal"]) if kind is None else kind["anomaly_type"],
            "type_confidence": None if kind is None else kind["type_confidence"],
            "type_scores": None if kind is None else kind["type_scores"],
            "type_runner_up": None if kind is None else kind["type_runner_up"],
            "score": round(float(ep["peak_score"]) / 100, 4),
            "criticality": ep["criticality"].lower(),
            "engine_signal": ep["signal"],
            "days": int(ep["days"]),
            "merchant_category": peak.merchant_category,
            "impact_dzd": round(
                sum(
                    result.facts[(ep["merchant_id"], day)].get("impact_dzd") or 0
                    for day in days.date_str
                ),
                0,
            ),
            "owner": facts.get("owner"),
            "headline": (facts.get("text_en") or {}).get("headline"),
            "source_split": source_split,
            "run_id": run_id,
            "cutoff": lineage["cutoff"],
        }
        explanation = explanation_from_facts(facts, peak, peak.date_str)
        episodes.append({"payload": payload, "explanation": explanation, "facts": facts})
    daily = result.daily.copy()
    if_explainer = result.models.get("if_explainer")
    alpha = result.meta["alpha"]
    lab = build_model_lab(daily, alpha, if_explainer)
    xai = build_xai(daily, alpha, if_explainer)
    # The engine's internal test split also denotes runtime data after training.
    daily["source_split"] = (
        daily.split.replace({"test": "live"}) if inputs is not None else daily.split
    )
    daily["episode_id"] = daily.episode_id.map(
        lambda value: f"{run_id}:{value}" if isinstance(value, str) else None
    )
    return json_safe(
        {
            "days": daily.to_dict("records"),
            "episodes": episodes,
            "meta": result.meta,
            "insights": {
                "systemic": result.systemic,
                "facts": {
                    f"{merchant}|{day}": fact for (merchant, day), fact in result.facts.items()
                },
                "activity": build_activity(result.tx),
                "model_lab": lab,
                "xai": xai,
            },
        }
    )


def main():
    # Files are created by the supervisor in a private temporary directory; never user inputs.
    source, target, run_id = sys.argv[1:]
    with Path(source).open("rb") as file:
        inputs = pickle.load(file)
    result = evaluate(inputs, run_id)
    with Path(target).open("wb") as file:
        pickle.dump(result, file)


if __name__ == "__main__":
    main()
