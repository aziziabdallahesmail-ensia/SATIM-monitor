"""E1 — Look Ahead: 7-day activity forecasting with uncertainty and backtesting.

Model: selected in notebooks/02_forecasting_benchmark.ipynb among 24 candidates (members listed in
artifacts/model_selection.json; current winner: a global Transformer multi-quantile network over the
last 28 days + calendar covariates, extensions/forecast_zoo.py). A global LightGBM quantile model
(P10/P50/P90, direct multi-horizon h = 1..7 on log1p(target)) is always fitted alongside: it is the
exact TreeSHAP explainer of the forecast drivers, and a member of the average only if selected.
Intervals are then calibrated with split-conformal residuals from the rolling
backtest (CQR), so the 80% band really covers ~80% of days.
Training targets exclude days flagged anomalous: we forecast *normal* activity,
which makes forecast-vs-actual gaps meaningful for operators.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import lightgbm as lgb

from .. import config

QUANTILES = (0.1, 0.5, 0.9)
HORIZON = 7
FEATURES = ["h", "dow_target", "weekend_target", "holiday_target", "lag_same_dow", "mean7", "median28",
            "trend", "zero_days7", "age", "cat_code", "dec_rate7"]


def _features(panel: pd.DataFrame, target: str, origins: list[pd.Timestamp]) -> pd.DataFrame:
    """One row per (merchant, origin, h), using only information available at the origin."""
    rows = []
    cats = {c: i for i, c in enumerate(sorted(panel.merchant_category.unique()))}
    hol = set(config.HOLIDAYS)
    for m, g in panel.groupby("merchant_id"):
        g = g.sort_values("date")
        dates = g.date.to_numpy()
        y = g[target].to_numpy(float)
        ok = g.is_anomaly.to_numpy() == 0
        n_dec, n_tx = g.n_dec.to_numpy(float), g.n_tx.to_numpy(float)
        cat = cats[g.merchant_category.iloc[0]]
        pos = {pd.Timestamp(d): i for i, d in enumerate(dates)}
        first = pd.Timestamp(dates[0])
        for T in origins:
            if T not in pos:
                continue
            t = pos[T]
            hist = y[: t + 1][ok[: t + 1]]
            if len(hist) < 7:
                continue
            mean7, med28 = float(hist[-7:].mean()), float(np.median(hist[-28:]))
            trend = float(np.log1p(hist[-7:].mean()) - np.log1p(hist[-28:].mean()))
            zero7 = int((y[max(0, t - 6): t + 1] == 0).sum())
            dec7 = float(n_dec[max(0, t - 6): t + 1].sum() / max(n_tx[max(0, t - 6): t + 1].sum(), 1))
            age = int((T - first).days)
            for h in range(1, HORIZON + 1):
                td = T + pd.Timedelta(days=h)
                j = pos.get(td - pd.Timedelta(days=7 * int(np.ceil(h / 7))))
                lag = y[j] if j is not None and j <= t and ok[j] else med28
                rows.append((m, T, td, h, td.dayofweek, int(td.dayofweek in config.WEEKEND_DOW),
                             int(td.strftime("%Y-%m-%d") in hol), lag, mean7, med28, trend, zero7, age, cat, dec7, med28))
    X = pd.DataFrame(rows, columns=["merchant_id", "origin", "date", "h", "dow_target", "weekend_target", "holiday_target",
                                    "lag_same_dow", "mean7", "median28", "trend", "zero_days7", "age", "cat_code",
                                    "dec_rate7", "level"])
    actual = panel.set_index(["merchant_id", "date"])[[target, "is_anomaly"]]
    return X.join(actual, on=["merchant_id", "date"])


def _fit(X: pd.DataFrame, target: str):
    tr = X.dropna(subset=[target])
    tr = tr[tr.is_anomaly == 0]
    yv = np.log1p(tr[target]) - np.log1p(tr.level)
    models = {}
    for q in QUANTILES:
        mdl = lgb.LGBMRegressor(objective="quantile", alpha=q, n_estimators=300, learning_rate=0.03,
                                num_leaves=15, min_child_samples=30, subsample=0.8, subsample_freq=1,
                                colsample_bytree=0.9, random_state=config.SEED, verbose=-1, deterministic=True, n_jobs=1,
                                force_row_wise=True)
        mdl.fit(tr[FEATURES], yv)
        models[q] = mdl
    return models


def _predict(models, X):
    out = {}
    for q, mdl in models.items():
        out[q] = np.clip(np.expm1(mdl.predict(X[FEATURES]) + np.log1p(X.level.to_numpy())), 0, None)
    P = np.vstack([out[q] for q in QUANTILES]).T
    P.sort(axis=1)  # no quantile crossing
    return P


KEYS = ["merchant_id", "date", "h"]


def _members():
    from ..pipeline.zoo import load_selection
    return list(load_selection()["forecast_members"])


def _ensemble(P_lgb, Xte, T, ctx):
    """Average the selected members (forecast_zoo), each trained only on information <= T. The
    production LightGBM-quantile model is always fitted (it carries the SHAP explanation) but only
    enters the average if it was selected. Point = mean of the members' P50; band = mean of the
    quantile-capable members' P10/P90 (LightGBM's band if none). Returns (P (n,3), {member: p50})."""
    from . import forecast_zoo as Z
    keys = Xte[KEYS].reset_index(drop=True)
    p50s, lo, hi = {}, [], []
    for name in ctx["members"]:
        if name == "lightgbm_quantile":
            p50s[name] = P_lgb[:, 1]
            lo.append(P_lgb[:, 0]); hi.append(P_lgb[:, 2])
            continue
        out = Z.run_origin(name, ctx["panel"], ctx["target"], ctx["Xz"], T, ctx["origins"])
        cols = [c for c in ("p10", "p50", "p90") if c in out]
        m = keys.merge(out[KEYS + cols], on=KEYS, how="left")
        p50s[name] = m.p50.fillna(pd.Series(P_lgb[:, 1])).to_numpy()   # member without a row -> LightGBM
        if "p10" in cols:
            lo.append(m.p10.fillna(pd.Series(P_lgb[:, 0])).to_numpy())
            hi.append(m.p90.fillna(pd.Series(P_lgb[:, 2])).to_numpy())
    if not lo:
        lo, hi = [P_lgb[:, 0]], [P_lgb[:, 2]]
    P = np.column_stack([np.mean(lo, 0), np.mean(list(p50s.values()), 0), np.mean(hi, 0)])
    P.sort(axis=1)
    if "lightgbm_quantile" not in p50s:
        p50s["lightgbm_quantile (explainer only)"] = P_lgb[:, 1]
    return P, p50s


def run_forecast(daily: pd.DataFrame, target: str = "n_tx", *, live: bool = False) -> dict:
    panel = daily[["merchant_id", "date", "merchant_category", target, "is_anomaly", "n_dec", "n_tx"]].copy() \
        if target != "n_tx" else daily[["merchant_id", "date", "merchant_category", "n_tx", "is_anomaly", "n_dec"]].copy()
    dates = sorted(panel.date.unique())
    last = pd.Timestamp(dates[-1])
    train_origins = [pd.Timestamp(d) for d in dates[14:-1]]

    # ---------------- rolling-origin backtest (each fold trained only on the past)
    # Calibration origins: targets inside the training period (<= train_end).
    # TEST origins: targets inside the test period (25 Oct - 13 Nov) -> genuine out-of-sample metrics;
    # the conformal margin is learned on calibration folds only, then applied to the test folds.
    train_end = pd.Timestamp(daily[daily.split == "train"].date.max())
    calib_origins = [train_end - pd.Timedelta(days=k) for k in (22, 15, 8)]
    test_origins = [train_end, train_end + pd.Timedelta(days=7), last - pd.Timedelta(days=7)]
    if live:
        test_origins = sorted({last - pd.Timedelta(days=k) for k in (21, 14, 7)}
                              - set(calib_origins))
    bt_origins = calib_origins + test_origins
    Xall = _features(panel, target, train_origins)
    # ensemble members selected in notebooks/02_forecasting_benchmark.ipynb (default: Transformer)
    from . import forecast_zoo as Z
    members = ["lightgbm_quantile"] if live else _members()
    # a foundation model (Timestral) needs its weights; offline without a cached copy -> it is dropped
    # from the average (logged in metrics) instead of crashing the platform
    unavailable = [m for m in members if not Z.available(m)]
    members = [m for m in members if m not in unavailable] or ["lightgbm_quantile"]
    ctx = dict(members=members, target=target, origins=train_origins, panel=Z.panel_of(daily, target))
    ensemble = members != ["lightgbm_quantile"]
    if ensemble:
        ctx["Xz"] = Z.frame(ctx["panel"], target, train_origins + [last])
    bt = []
    for T in bt_origins:
        Xtr = Xall[Xall.date <= T]
        Xte = Xall[(Xall.origin == T)].dropna(subset=[target])
        if Xte.empty or Xtr[Xtr.is_anomaly == 0][target].dropna().empty:
            continue
        P = _predict(_fit(Xtr, target), Xte)
        mp = {"lightgbm_quantile": P[:, 1]}
        if ensemble:
            P, mp = _ensemble(P, Xte, T, ctx)
        # keep every member's P50 so the console can show how each member did out of sample
        mcols = {f"m__{k.split(' ')[0]}": v for k, v in mp.items()}
        bt.append(Xte.assign(p10=P[:, 0], p50=P[:, 1], p90=P[:, 2], **mcols,
                             fold="calibration" if T in calib_origins else "test"))
    bt = pd.concat(bt) if bt else pd.DataFrame()

    def scores(ok, conf):
        y = ok[target]
        wape = float(np.abs(y - ok.p50).sum() / max(y.sum(), 1))
        wape_naive = float(np.abs(y - ok.lag_same_dow).sum() / max(y.sum(), 1))
        net = ok.groupby("date").agg(y=(target, "sum"), p50=("p50", "sum"), naive=("lag_same_dow", "sum"))
        return dict(wape_model=round(wape, 4), wape_seasonal_naive=round(wape_naive, 4),
                    improvement_vs_naive=round(1 - wape / wape_naive, 4) if wape_naive else None,
                    mae_model=round(float(np.abs(y - ok.p50).mean()), 3),
                    coverage80_raw=round(float(((y >= ok.p10) & (y <= ok.p90)).mean()), 4),
                    coverage80_calibrated=round(float(((y >= ok.p10 - conf) & (y <= ok.p90 + conf)).mean()), 4),
                    network_wape_model=round(float(np.abs(net.y - net.p50).sum() / max(net.y.sum(), 1)), 4),
                    network_wape_naive=round(float(np.abs(net.y - net.naive).sum() / max(net.y.sum(), 1)), 4),
                    points=int(len(ok)), date_from=ok.date.min().strftime("%Y-%m-%d"), date_to=ok.date.max().strftime("%Y-%m-%d"))

    metrics, conf = {}, 0.0
    if len(bt):
        ok = bt[bt.is_anomaly == 0]
        cal, tst = ok[ok.fold == "calibration"], ok[ok.fold == "test"]
        if len(cal):
            conf = float(np.quantile(np.maximum(cal.p10 - cal[target], cal[target] - cal.p90), 0.8))
        member_cols = [c for c in tst.columns if c.startswith("m__")]
        members_test = {c[3:]: round(float(np.abs(tst[target] - tst[c]).sum() / max(tst[target].sum(), 1)), 4)
                        for c in member_cols if tst[c].notna().all()}
        evaluation = ("Rolling-origin backtest on observed days" if live else
                      "TEST period (targets 25 Oct - 13 Nov), conformal margin fitted on calibration folds only")
        metrics = dict(scores(tst, conf) if len(tst) else {}, conformal_margin=round(conf, 3), members_test_wape=members_test,
                       evaluation=evaluation, train_backtest=scores(cal, conf) if len(cal) else None,
                       origins_calibration=[d.strftime("%Y-%m-%d") for d in calib_origins],
                       origins_test=[d.strftime("%Y-%m-%d") for d in test_origins])

    # ---------------- final model on all history, forecast next 7 days
    models = _fit(Xall, target)
    Xf = _features(panel, target, [last]).reset_index(drop=True)
    P = _predict(models, Xf)
    p50s = {"lightgbm_quantile": P[:, 1]}
    if ensemble:
        P, p50s = _ensemble(P, Xf, last, ctx)
    Xf = Xf.assign(p10=np.clip(P[:, 0] - conf, 0, None), p50=P[:, 1], p90=P[:, 2] + conf)
    fc = Xf[["merchant_id", "date", "h", "p10", "p50", "p90", "level"]].copy().reset_index(drop=True)
    fc["members"] = [{k: round(float(v[i]), 3) for k, v in p50s.items()} for i in range(len(fc))]
    # operator alerts from the look-ahead
    fc["alert"] = None
    fc.loc[fc.p50 < 0.65 * fc.level, "alert"] = "EXPECTED_DROP"
    fc.loc[fc.p90 > 1.8 * fc.level.clip(lower=3), "alert"] = "CAPACITY_PEAK"
    net_fc = fc.groupby("date").agg(p50=("p50", "sum"), p10=("p10", "sum"), p90=("p90", "sum")).reset_index()
    # sum of quantiles over-states the spread of a sum: shrink to the sqrt-of-variance band
    spread_lo = np.sqrt(((fc.p50 - fc.p10) ** 2).groupby(fc.date).sum()).to_numpy()
    spread_hi = np.sqrt(((fc.p90 - fc.p50) ** 2).groupby(fc.date).sum()).to_numpy()
    net_fc["p10"] = (net_fc.p50 - spread_lo).clip(lower=0)
    net_fc["p90"] = net_fc.p50 + spread_hi
    # ---- explainability: exact TreeSHAP of the LightGBM member's P50 (native pred_contrib); it
    # reconstructs that member exactly (fc.members["lightgbm_quantile"]); the final P50 is the members' mean.
    # Model output = log1p(forecast) - log1p(level); contributions are additive in that space,
    # so exp(phi) - 1 reads as "this feature moves the forecast by +x %".
    contrib = models[0.5].predict(Xf[FEATURES], pred_contrib=True)
    fc["shap"] = [dict(base=round(float(c[-1]), 4), level=round(float(lv), 2),
                       values={f: round(float(v), 4) for f, v in zip(FEATURES, c[:-1])},
                       features={f: (round(float(x), 4) if isinstance(x, (int, float, np.floating, np.integer)) else x)
                                 for f, x in zip(FEATURES, row)})
                  for c, lv, row in zip(contrib, Xf.level.to_numpy(), Xf[FEATURES].to_numpy())]
    hist_contrib = models[0.5].predict(Xall[FEATURES].sample(min(3000, len(Xall)), random_state=config.SEED), pred_contrib=True)
    importance = {f: round(float(np.abs(hist_contrib[:, i]).mean()), 4) for i, f in enumerate(FEATURES)}
    bt_cols = ["merchant_id", "origin", "date", "h", "p10", "p50", "p90", target, "lag_same_dow", "is_anomaly", "fold"]
    backtest = bt[bt_cols + [c for c in bt.columns if c.startswith("m__")]] \
        .rename(columns={target: "actual", "lag_same_dow": "naive"}) if len(bt) else pd.DataFrame()
    if metrics:
        metrics["model"] = " + ".join(members)
        if unavailable:
            metrics["unavailable_members"] = unavailable
    return dict(target=target, forecast=fc, network=net_fc, metrics=metrics, backtest=backtest,
                importance=importance, origin=last.strftime("%Y-%m-%d"), members=members)
