"""Machine-learning engine (Quant blueprint Sections 4, 6, 9).

Target   : forward 30-day (21 trading days) and 90-day (63 trading days) log return of a stock MINUS the
           Nifty 50 log return over the same window ("excess return").
Samples  : one row per stock per month-end, features use only information available on that date
           (prices up to the date; annual statements only ~75 days after the financial year ends).
Features : technical indicators + point-in-time fundamentals + valuation, converted to cross-sectional
           percentile ranks on each date (robust to outliers, comparable across time).
Testing  : expanding-window walk-forward. A training sample is used only if its target window ended
           before the test date (purging), so no future information leaks into the model.
Models   : baseline (predict 0 = "matches the index"), Ridge, Random Forest, LightGBM.
A model is used for forecasts only if it beats the baseline out of sample (mean rank IC > 0.02 and an
overlap-adjusted t-stat > 2)."""
import json
import logging
import math
from datetime import date, datetime

import numpy as np
import pandas as pd

from . import db, metrics, technical

log = logging.getLogger("ml")
HORIZONS = {"30d": 21, "90d": 63}
FUND_LAG_DAYS = 75          # annual results are public ~2-3 months after year-end
TECH_FEATURES = ["rsi14", "macd_hist_pct", "macd_pct", "bb_pctb", "bb_width_pct", "stoch_k", "atr_pct", "adx14", "obv_slope",
                 "roc_5", "roc_21", "roc_63", "roc_126", "roc_252", "ema20_gap", "sma50_gap", "sma200_gap", "dist_52wh",
                 "vol_21", "vol_63", "vol_ratio", "vwap20_gap", "cci20", "williams_r", "beta_252", "idio_vol_252"]
FUND_FEATURES = ["roe", "roce", "op_margin", "net_margin", "rev_growth", "ni_growth", "debt_equity", "cfo_pat", "accruals",
                 "asset_turnover", "current_ratio", "pe", "pb", "earnings_yield", "fcf_yield", "log_mcap", "piotroski_lite"]
FEATURES = TECH_FEATURES + FUND_FEATURES
FEATURE_LABELS = {
    "roc_252": "12-month momentum", "roc_126": "6-month momentum", "roc_63": "3-month momentum", "roc_21": "1-month return",
    "roc_5": "1-week return", "rsi14": "RSI", "macd_hist_pct": "MACD histogram", "macd_pct": "MACD", "bb_pctb": "Bollinger %B",
    "bb_width_pct": "Bollinger width", "stoch_k": "Stochastic %K", "atr_pct": "ATR (volatility)", "adx14": "ADX (trend strength)",
    "obv_slope": "OBV (volume flow)", "ema20_gap": "Distance from EMA20", "sma50_gap": "Distance from SMA50",
    "sma200_gap": "Distance from SMA200", "dist_52wh": "Distance from 52-week high", "vol_21": "1-month volatility",
    "vol_63": "3-month volatility", "vol_ratio": "Volume vs average", "vwap20_gap": "Distance from VWAP", "cci20": "CCI",
    "williams_r": "Williams %R", "beta_252": "Beta", "idio_vol_252": "Stock-specific volatility", "roe": "ROE", "roce": "ROCE",
    "op_margin": "Operating margin", "net_margin": "Net margin", "rev_growth": "Revenue growth", "ni_growth": "Profit growth",
    "debt_equity": "Debt/Equity", "cfo_pat": "Cash conversion (CFO/PAT)", "accruals": "Accruals", "asset_turnover": "Asset turnover",
    "current_ratio": "Current ratio", "pe": "P/E", "pb": "P/B", "earnings_yield": "Earnings yield", "fcf_yield": "FCF yield",
    "log_mcap": "Size (market cap)", "piotroski_lite": "Financial-strength checklist",
}


# ---------------------------------------------------------------- data
def load_prices():
    px = db.query("SELECT symbol, date, open, high, low, close, volume FROM prices_daily WHERE close IS NOT NULL ORDER BY date")
    px["date"] = pd.to_datetime(px["date"])
    return px


def _fund_table(fin):
    """Per symbol, per financial year: fundamentals + the date they became public."""
    A = fin[fin.freq == "A"].pivot_table(index=["symbol", "period_end"], columns="item", values="value", aggfunc="last").reset_index()
    if A.empty:
        return A
    A = A.sort_values(["symbol", "period_end"])
    g = A.groupby("symbol")
    sd = lambda a, b: a / b.where(b.abs() > 0)  # noqa: E731
    col = lambda k: A[k] if k in A else pd.Series(np.nan, index=A.index)  # noqa: E731
    out = pd.DataFrame({"symbol": A.symbol, "known_from": pd.to_datetime(A.period_end) + pd.Timedelta(days=FUND_LAG_DAYS)})
    ni, rev, eq, ta = col("net_income"), col("revenue"), col("equity"), col("total_assets")
    out["roe"] = sd(ni, eq)
    out["roce"] = sd(col("ebit"), ta - col("current_liabilities"))
    out["op_margin"] = sd(col("operating_income"), rev)
    out["net_margin"] = sd(ni, rev)
    out["rev_growth"] = g["revenue"].pct_change() if "revenue" in A else np.nan
    out["ni_growth"] = sd(ni - g["net_income"].shift(), g["net_income"].shift().abs()) if "net_income" in A else np.nan
    out["debt_equity"] = sd(col("total_debt").fillna(0), eq.where(eq > 0))
    out["cfo_pat"] = sd(col("cfo"), ni.where(ni > 0))
    out["accruals"] = sd(ni - col("cfo"), ta)
    out["asset_turnover"] = sd(rev, ta)
    out["current_ratio"] = sd(col("current_assets"), col("current_liabilities"))
    out["eps"] = sd(ni, col("shares"))
    out["bvps"] = sd(eq, col("shares"))
    out["ebit"], out["net_debt"] = col("ebit"), col("total_debt").fillna(0) - col("cash").fillna(0)
    out["fcf"], out["shares"] = col("fcf"), col("shares")
    roa = sd(ni, ta)
    pl = (roa > 0).astype(float) + (col("cfo") > 0).astype(float) + (col("cfo") > ni).astype(float) \
        + (roa > roa.groupby(A.symbol).shift()).astype(float) + (out["current_ratio"] > out.groupby("symbol")["current_ratio"].shift()).astype(float)
    out["piotroski_lite"] = pl
    return out.replace([np.inf, -np.inf], np.nan)


def build_panel(px=None, include_latest=True):
    """Month-end panel of features + forward excess-return targets."""
    px = load_prices() if px is None else px
    nifty = px[px.symbol == "^NIFTY50"].set_index("date")["close"].astype(float)
    nifty_lr = np.log(nifty).diff()
    fund = _fund_table(metrics.load_financials())
    fund_by = dict(tuple(fund.groupby("symbol"))) if len(fund) else {}
    rows = []
    for sym, p in px[px.symbol.isin(db.universe())].groupby("symbol"):
        p = p.set_index("date").sort_index()
        if len(p) < 300:
            continue
        ind = technical.indicators(p)
        c = p["close"].astype(float)
        lr = np.log(c).diff()
        nl = nifty_lr.reindex(lr.index)
        cov = lr.rolling(252, min_periods=120).cov(nl)
        var = nl.rolling(252, min_periods=120).var()
        ind["beta_252"] = cov / var
        ind["idio_vol_252"] = (lr - ind["beta_252"] * nl).rolling(252, min_periods=120).std() * np.sqrt(252) * 100
        # targets: forward log excess return
        nc = nifty.reindex(c.index).ffill()
        for name, h in HORIZONS.items():
            ind[f"y_{name}"] = (np.log(c.shift(-h) / c) - np.log(nc.shift(-h) / nc)) * 100
        ind["close"] = c
        # month-end sampling (+ the latest date for live predictions)
        me = ind.groupby(ind.index.to_period("M")).tail(1)
        if include_latest and ind.index[-1] not in me.index:
            me = pd.concat([me, ind.tail(1)])
        me = me.copy()
        me["symbol"] = sym
        f = fund_by.get(sym)
        if f is not None and len(f):
            me = pd.merge_asof(me.reset_index().rename(columns={"index": "date"}).sort_values("date"),
                               f.sort_values("known_from"), left_on="date", right_on="known_from", by="symbol", direction="backward")
            mcap = me["close"] * me["shares"]
            me["pe"] = me["close"] / me["eps"].where(me["eps"] > 0)
            me["pb"] = me["close"] / me["bvps"].where(me["bvps"] > 0)
            ev = mcap + me["net_debt"]
            me["earnings_yield"] = me["ebit"] / ev.where(ev > 0)
            me["fcf_yield"] = me["fcf"] / mcap
            me["log_mcap"] = np.log(mcap.where(mcap > 0))
        else:
            me = me.reset_index().rename(columns={"index": "date"})
        rows.append(me)
    panel = pd.concat(rows, ignore_index=True)
    if "date" not in panel:
        panel = panel.rename(columns={"level_0": "date"})
    for f in FEATURES:
        if f not in panel:
            panel[f] = np.nan
    panel = panel.replace([np.inf, -np.inf], np.nan)
    return panel[["date", "symbol", "close"] + FEATURES + [f"y_{h}" for h in HORIZONS]]


def rank_features(panel):
    """Cross-sectional percentile ranks per date (0..1); missing -> 0.5 (neutral)."""
    X = panel.groupby("date")[FEATURES].rank(pct=True)
    return X.fillna(0.5)


# ---------------------------------------------------------------- models
def make_models():
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.linear_model import Ridge
    models = {
        "ridge": lambda: Ridge(alpha=10.0),
        "random_forest": lambda: RandomForestRegressor(n_estimators=200, max_depth=6, min_samples_leaf=50,
                                                       max_features=0.4, n_jobs=-1, random_state=7),
    }
    try:
        import lightgbm as lgb
        models["lightgbm"] = lambda: lgb.LGBMRegressor(n_estimators=300, learning_rate=0.03, num_leaves=15, min_child_samples=80,
                                                       subsample=0.8, subsample_freq=1, colsample_bytree=0.7, reg_lambda=5.0,
                                                       random_state=7, verbose=-1)
    except ImportError:
        pass
    return models


def _spearman(a, b):
    if len(a) < 10:
        return np.nan
    ra, rb = pd.Series(a).rank(), pd.Series(b).rank()
    return float(np.corrcoef(ra, rb)[0, 1])


def _norm_cdf(x):
    return 0.5 * (1 + np.vectorize(math.erf)(np.asarray(x) / math.sqrt(2)))


def walk_forward(panel, X, horizon, h_days, min_train_months=24, refit_every=3):
    """Expanding-window, purged walk-forward. Returns per-model out-of-sample predictions."""
    y = panel[f"y_{horizon}"]
    y_clip = y.clip(y.quantile(0.01), y.quantile(0.99))
    dates = np.array(sorted(panel["date"].unique()))
    # a sample's target window ends ~h_days trading days (~h_days*1.45 calendar days) after its date
    end_date = panel["date"] + pd.to_timedelta(int(h_days * 1.45) + 3, unit="D")
    test_dates = [d for d in dates[min_train_months:] if y[panel["date"] == d].notna().sum() > 30]
    models = make_models()
    preds = {m: pd.Series(np.nan, index=panel.index) for m in models}
    resid_sd = {m: [] for m in models}
    fitted, last_fit = {}, None
    for i, d in enumerate(test_dates):
        if last_fit is None or i % refit_every == 0:
            tr = (end_date < d) & y.notna()
            if tr.sum() < 2000:
                continue
            for m, mk in models.items():
                est = mk()
                est.fit(X[tr], y_clip[tr])
                fitted[m] = est
                resid_sd[m].append(float(np.std(y_clip[tr] - est.predict(X[tr]))))
            last_fit = d
        te = (panel["date"] == d) & y.notna()
        for m, est in fitted.items():
            preds[m][te] = est.predict(X[te])
    return preds, {m: float(np.mean(v)) if v else None for m, v in resid_sd.items()}


def evaluate(panel, preds, resid_sd, horizon, h_days):
    y = panel[f"y_{horizon}"]
    out = {}
    cands = dict(preds)
    cands["baseline"] = pd.Series(0.0, index=panel.index).where(next(iter(preds.values())).notna())
    for m, p in cands.items():
        ok = p.notna() & y.notna()
        if ok.sum() < 200:
            continue
        df = pd.DataFrame({"date": panel.loc[ok, "date"], "p": p[ok], "y": y[ok]})
        ics = df.groupby("date").apply(lambda g: _spearman(g.p, g.y), include_groups=False).dropna() if m != "baseline" else pd.Series(dtype=float)
        n = len(ics)
        overlap = max(1.0, h_days / 21)           # monthly samples overlap for 90-day targets
        t = float(ics.mean() / ics.std() * math.sqrt(n / overlap)) if n > 2 and ics.std() > 0 else 0.0

        def decile_spread(g):
            if len(g) < 50:
                return np.nan
            q = g.p.rank(pct=True)
            return g.y[q >= 0.9].mean() - g.y[q <= 0.1].mean()
        spread = df.groupby("date").apply(decile_spread, include_groups=False).dropna() if m != "baseline" else pd.Series(dtype=float)
        rec = {
            "n_predictions": int(ok.sum()), "n_test_months": int(df.date.nunique()),
            "test_from": str(df.date.min().date()), "test_to": str(df.date.max().date()),
            "mean_ic": float(ics.mean()) if n else 0.0, "ic_tstat": t, "ic_positive_share": float((ics > 0).mean()) if n else None,
            "hit_rate": float((np.sign(df.p) == np.sign(df.y)).mean()) if m != "baseline" else float((df.y > 0).mean()),
            "mae": float((df.p - df.y).abs().mean()), "rmse": float(np.sqrt(((df.p - df.y) ** 2).mean())),
            "top_minus_bottom_decile": float(spread.mean()) if len(spread) else None,
            "ic_series": [[str(k.date()), round(float(v), 4)] for k, v in ics.items()],
        }
        if m != "baseline" and resid_sd.get(m):
            prob = _norm_cdf(df.p / resid_sd[m])
            bins = np.clip((prob * 10).astype(int), 0, 9)
            cal = []
            for b in range(10):
                sel = bins == b
                if sel.sum() >= 20:
                    cal.append([round((b + 0.5) / 10, 2), round(float(prob[sel].mean()), 3), round(float((df.y[sel] > 0).mean()), 3), int(sel.sum())])
            rec["calibration"] = cal  # [bin centre, mean predicted P(outperform), actual share, count]
            rec["brier"] = float(np.mean((prob - (df.y > 0)) ** 2))
            rec["resid_sd"] = resid_sd[m]
        out[m] = rec
    return out


# ---------------------------------------------------------------- weekly: evaluate & choose
def train_evaluate():
    db.init()
    px = load_prices()
    panel = build_panel(px, include_latest=False)
    X = rank_features(panel)
    run_at = datetime.now().isoformat(timespec="minutes")
    for horizon, h_days in HORIZONS.items():
        preds, rsd = walk_forward(panel, X, horizon, h_days)
        res = evaluate(panel, preds, rsd, horizon, h_days)
        best = max((m for m in res if m != "baseline"), key=lambda m: res[m]["mean_ic"], default=None)
        validated = bool(best and res[best]["mean_ic"] > 0.02 and res[best]["ic_tstat"] > 2.0)
        rows = [{"horizon": horizon, "model": m, "run_at": run_at, "chosen": int(m == best and validated),
                 "validated": int(validated), "data": json.dumps(r)} for m, r in res.items()]
        db.execute("DELETE FROM model_perf WHERE horizon=?", (horizon,))
        db.upsert("model_perf", rows)
        db.set_meta(f"model:{horizon}", json.dumps({"model": best, "validated": validated, "run_at": run_at,
                                                    "resid_sd": res.get(best, {}).get("resid_sd"),
                                                    "mean_ic": res.get(best, {}).get("mean_ic")}))
        log.info("%s: best=%s IC=%.3f t=%.2f validated=%s", horizon, best, res[best]["mean_ic"] if best else 0,
                 res[best]["ic_tstat"] if best else 0, validated)
    db.set_meta("ml_trained", run_at)


# ---------------------------------------------------------------- daily: fit chosen model & predict today
def predict_latest(px=None):
    """Returns {horizon: DataFrame(symbol, pred_excess, p_outperform, drivers)} for the latest date."""
    panel = build_panel(px)
    X = rank_features(panel)
    latest_date = panel.groupby("symbol")["date"].transform("max")
    is_latest = (panel["date"] == latest_date) & (panel["date"] >= panel["date"].max() - pd.Timedelta(days=7))
    out = {}
    for horizon, h_days in HORIZONS.items():
        meta = json.loads(db.get_meta(f"model:{horizon}") or "{}")
        name = meta.get("model")
        models = make_models()
        if not name or name not in models:
            continue
        y = panel[f"y_{horizon}"]
        y_clip = y.clip(y.quantile(0.01), y.quantile(0.99))
        end_date = panel["date"] + pd.to_timedelta(int(h_days * 1.45) + 3, unit="D")
        tr = y.notna() & (end_date < panel["date"].max())
        est = models[name]()
        est.fit(X[tr], y_clip[tr])
        Xl = X[is_latest]
        pred = est.predict(Xl)
        sd = meta.get("resid_sd") or float(np.std(y_clip[tr] - est.predict(X[tr])))
        drivers = _drivers(est, name, Xl)
        out[horizon] = pd.DataFrame({"symbol": panel.loc[is_latest, "symbol"].values, "pred_excess": pred,
                                     "p_outperform": _norm_cdf(pred / sd), "drivers": drivers,
                                     "model": name, "validated": meta.get("validated", False),
                                     "mean_ic": meta.get("mean_ic"), "trained": meta.get("run_at")})
    return out


def _drivers(est, name, Xl, k=4):
    """Top features pushing each prediction up / down."""
    try:
        if name == "lightgbm":
            contrib = est.predict(Xl, pred_contrib=True)[:, :-1]
        elif name == "ridge":
            contrib = (Xl.values - 0.5) * est.coef_
        else:
            imp = est.feature_importances_
            contrib = (Xl.values - 0.5) * imp * np.sign(np.corrcoef(Xl.values.T, est.predict(Xl))[-1, :-1])
    except Exception:
        return [[] for _ in range(len(Xl))]
    out = []
    for row in contrib:
        order = np.argsort(-np.abs(row))[:k]
        out.append([[FEATURE_LABELS.get(FEATURES[j], FEATURES[j]), round(float(row[j]), 3)] for j in order if row[j] != 0])
    return out
