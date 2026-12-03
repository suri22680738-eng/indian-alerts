"""Prediction & risk engine (Quant blueprint Sections 4.3, 5, 7, 12).

For each stock and horizon (30 / 90 days) it produces a DISTRIBUTION, not a target price:
  * volatility forecast  - GARCH(1,1) on daily returns (falls back to EWMA if GARCH fails)
  * expected return      - validated ML excess-return forecast + long-run market return; if no ML model
                           passed walk-forward validation, a heavily shrunk historical drift is used instead
  * Monte Carlo          - 10,000 paths built by bootstrapping the stock's own daily returns (fat tails kept),
                           rescaled to the GARCH volatility and centred on the expected return
  * outputs              - median / 10th / 90th percentile price, P(gain), P(beat Nifty), VaR & CVaR,
                           bull / base / bear scenarios, valuation range, key model drivers
Risk ratios (1 year): Sharpe, Sortino, max drawdown, VaR/CVaR 95%, beta, Treynor, information ratio."""
import json
import logging
import math
from datetime import date

import numpy as np
import pandas as pd

from . import db, metrics, ml, zones

log = logging.getLogger("forecast")
RF_ANNUAL = 0.065          # Indian risk-free rate proxy (~91-day T-bill)
MARKET_ANNUAL = 0.11       # long-run Nifty expected return used as the market drift
N_PATHS = 10000
rng = np.random.default_rng(42)


def garch_vol(lr):
    """Annualised volatility forecast (decimal) from GARCH(1,1); EWMA fallback."""
    r = lr.dropna().tail(750) * 100
    if len(r) < 250:
        return float(r.std() / 100 * math.sqrt(252)) if len(r) > 20 else None, "sample"
    try:
        from arch import arch_model
        res = arch_model(r, mean="Constant", vol="GARCH", p=1, q=1, dist="t", rescale=False).fit(disp="off", show_warning=False)
        var21 = res.forecast(horizon=21, reindex=False).variance.values[-1].mean()   # avg daily variance, next month
        v = math.sqrt(var21 * 252) / 100
        if 0.03 < v < 2.5:
            return v, "GARCH(1,1)"
    except Exception:
        pass
    ew = (r ** 2).ewm(alpha=0.06).mean().iloc[-1]
    return math.sqrt(ew * 252) / 100, "EWMA"


def risk_metrics(lr, nifty_lr):
    r = lr.dropna().tail(252)
    if len(r) < 120:
        return {}
    rf_d = RF_ANNUAL / 252
    ex = r - rf_d
    out = {"ann_return_pct": float((math.exp(r.sum() * 252 / len(r)) - 1) * 100),
           "ann_vol_pct": float(r.std() * math.sqrt(252) * 100),
           "sharpe": float(ex.mean() / r.std() * math.sqrt(252)) if r.std() > 0 else None}
    dn = r[r < 0]
    out["sortino"] = float(ex.mean() / math.sqrt((dn ** 2).mean()) * math.sqrt(252)) if len(dn) > 5 else None
    wealth = np.exp(r.cumsum())
    out["max_drawdown_pct"] = float((wealth / wealth.cummax() - 1).min() * 100)
    simple = np.expm1(r)
    out["var95_1d_pct"] = float(-np.percentile(simple, 5) * 100)
    out["cvar95_1d_pct"] = float(-simple[simple <= np.percentile(simple, 5)].mean() * 100)
    n = nifty_lr.reindex(r.index).dropna()
    rr = r.reindex(n.index)
    if len(n) > 120 and n.var() > 0:
        beta = float(np.cov(rr, n)[0, 1] / n.var())
        out["beta_1y"] = beta
        ann_ex = (math.exp(r.mean() * 252) - 1) - RF_ANNUAL
        out["treynor"] = float(ann_ex / beta) if abs(beta) > 0.1 else None
        active = rr - n
        out["information_ratio"] = float(active.mean() / active.std() * math.sqrt(252)) if active.std() > 0 else None
    return out


def monte_carlo(lr, price, h_days, mu_total, vol_annual):
    """Bootstrap the stock's own standardised daily returns, rescale to vol_annual, centre on mu_total (log)."""
    r = lr.dropna().tail(750).values
    if len(r) < 120 or not price or not vol_annual:
        return None
    z = (r - r.mean()) / r.std()
    sig_d = vol_annual / math.sqrt(252)
    idx = rng.integers(0, len(z), size=(N_PATHS, h_days))
    shocks = z[idx].sum(axis=1) * sig_d
    # log-normal drift correction so that E[price] reflects mu_total
    log_ret = mu_total - 0.5 * (sig_d ** 2) * h_days + shocks
    terminal = price * np.exp(log_ret)
    ret = terminal / price - 1
    tail = ret[ret <= np.percentile(ret, 5)]
    return {
        "p10": float(np.percentile(terminal, 10)), "p25": float(np.percentile(terminal, 25)), "p50": float(np.median(terminal)),
        "p75": float(np.percentile(terminal, 75)), "p90": float(np.percentile(terminal, 90)),
        "p_gain": float((ret > 0).mean()), "p_loss_10": float((ret < -0.10).mean()),
        "var95_pct": float(-np.percentile(ret, 5) * 100), "cvar95_pct": float(-tail.mean() * 100),
        "hist": np.histogram(ret * 100, bins=30)[0].tolist(),
        "hist_edges": [round(float(e), 2) for e in np.histogram(ret * 100, bins=30)[1]],
    }


def valuation_range(m, peers_ev_ebitda, band_pe, band_pb):
    """Fair-value ranges per method (per share, Rs). Each: [low, mid, high, note]."""
    out = {}
    eps, bvps, price = m.get("eps_ttm"), m.get("bvps"), m.get("price")
    if eps and eps > 0 and len(band_pe) >= 24:
        lo, mid, hi = np.percentile(band_pe, [20, 50, 80])
        out["P/E band"] = [eps * lo, eps * mid, eps * hi, f"TTM EPS {eps:.1f} x own 5-yr P/E (20th-80th pct {lo:.1f}-{hi:.1f})"]
    if bvps and bvps > 0 and len(band_pb) >= 24:
        lo, mid, hi = np.percentile(band_pb, [20, 50, 80])
        out["P/B band"] = [bvps * lo, bvps * mid, bvps * hi, f"Book value {bvps:.1f} x own 5-yr P/B ({lo:.2f}-{hi:.2f})"]
    ebitda_cr, mcap_cr = m.get("ttm_ebitda_cr"), m.get("mcap_cr")
    if ebitda_cr and ebitda_cr > 0 and len(peers_ev_ebitda) >= 5 and m.get("shares") and not m.get("is_financial"):
        lo, mid, hi = np.percentile(peers_ev_ebitda, [25, 50, 75])
        nd = (m.get("net_debt_cr") or 0)
        per = lambda mult: (mult * ebitda_cr - nd) * 1e7 / m["shares"]  # noqa: E731
        out["EV/EBITDA (peers)"] = [per(lo), per(mid), per(hi), f"TTM EBITDA x industry EV/EBITDA ({lo:.1f}-{hi:.1f}x)"]
    fcf, shares = m.get("fcf_base"), m.get("shares")
    if fcf and fcf > 0 and shares and not m.get("is_financial"):
        g = min(max((m.get("rev_cagr_3y_pct") or 8) / 100, 0.0), 0.18)
        nd = (m.get("net_debt_cr") or 0) * 1e7
        vals = [metrics.dcf_value(fcf, gg, shares, nd, discount=dr) for dr in (0.13, 0.12, 0.11) for gg in (max(g - 0.03, 0), g, g + 0.03)]
        vals = [v for v in vals if v and v > 0]
        if vals:
            out["DCF (sensitivity)"] = [min(vals), float(np.median(vals)), max(vals), f"FCF growth {g*100:.0f}% +/-3 pts, discount 11-13%, terminal 5%"]
    if price:
        out = {k: [round(v[0], 2), round(v[1], 2), round(v[2], 2), v[3]] for k, v in out.items() if v[1] and 0.05 * price < v[1] < 20 * price}
    return out


def run_all():
    db.init()
    W = metrics.load_wide()
    if W.empty:
        return
    px = ml.load_prices()
    nifty = px[px.symbol == "^NIFTY50"].set_index("date")["close"].astype(float)
    nifty_lr = np.log(nifty).diff()
    try:
        ml_preds = ml.predict_latest(px)
    except Exception as e:
        log.exception("ML prediction failed: %s", e)
        ml_preds = {}
    ml_by = {h: d.set_index("symbol") for h, d in ml_preds.items()}
    fin = metrics.load_financials()
    fin_by = dict(tuple(fin.groupby("symbol")))
    as_of = date.today().isoformat()
    rows, risk_rows, zone_rows = [], [], {}
    mc30 = None
    for sym, p in px[px.symbol.isin(W.index)].groupby("symbol"):
        m = W.loc[sym].to_dict()
        p = p.set_index("date").sort_index()
        c = p["close"].astype(float)
        lr = np.log(c).diff()
        price = float(c.iloc[-1])
        vol, vol_model = garch_vol(lr)
        risk = risk_metrics(lr, nifty_lr)
        risk_rows += [{"symbol": sym, "metric": k, "value": v, "as_of": as_of} for k, v in risk.items() if v is not None and np.isfinite(v)]
        # valuation inputs
        A = metrics._pivot(fin_by.get(sym, fin.iloc[0:0]), "A")
        band_pe, band_pb = [], []
        if len(A) and "net_income" in A and "shares" in A:
            eps_s = (A["net_income"] / A["shares"]).dropna()
            bv_s = (A["equity"] / A["shares"]).dropna() if "equity" in A else pd.Series(dtype=float)
            for s_, lst in ((eps_s, band_pe), (bv_s, band_pb)):
                s_.index = pd.to_datetime(s_.index) + pd.Timedelta(days=60)
                mp = c.resample("ME").last().dropna()
                for d, cl in mp.items():
                    k = s_[s_.index <= d]
                    if len(k) and k.iloc[-1] > 0:
                        lst.append(cl / k.iloc[-1])
        fcfs = A["fcf"].tail(3).dropna() if len(A) and "fcf" in A else pd.Series(dtype=float)
        last = lambda k: float(np.nan_to_num(A[k].iloc[-1])) if len(A) and k in A else 0.0  # noqa: E731
        vm = dict(m, fcf_base=float(fcfs.mean()) if len(fcfs) else None, ttm_ebitda_cr=None,
                  net_debt_cr=(last("total_debt") - last("cash")) / 1e7)
        if m.get("ev_ebitda") and m.get("ev_ebitda") > 0 and m.get("mcap_cr"):
            vm["ttm_ebitda_cr"] = (m["mcap_cr"] + (vm["net_debt_cr"] or 0)) / m["ev_ebitda"]
        peers = W[(W.industry == m.get("industry")) & W.ev_ebitda.between(1, 80)].ev_ebitda.dropna().values if "ev_ebitda" in W else []
        valuation = valuation_range(vm, peers, band_pe, band_pb)
        hist_mu = float(lr.dropna().tail(750).mean() * 252) if lr.notna().sum() > 250 else 0.0
        for horizon, h in ml.HORIZONS.items():
            mkt = math.log(1 + MARKET_ANNUAL) * h / 252
            beta = risk.get("beta_1y") or 1.0
            pr = ml_by.get(horizon)
            ml_row = pr.loc[sym] if pr is not None and sym in pr.index else None
            if ml_row is not None and bool(ml_row["validated"]):
                excess = float(ml_row["pred_excess"]) / 100
                source = f"ML ({ml_row['model']}) + market drift"
            else:
                excess = 0.25 * (hist_mu - math.log(1 + MARKET_ANNUAL)) * h / 252   # heavily shrunk own history
                source = "Statistical (shrunk historical drift)"
            mu = beta * mkt + excess
            mc = monte_carlo(lr, price, h, mu, vol)
            if not mc:
                continue
            exp_ret = (math.exp(mu) - 1) * 100
            data = {
                "price": price, "horizon_days": h, "expected_return_pct": round(exp_ret, 2),
                "expected_excess_pct": round(excess * 100, 2), "method": source,
                "vol_annual_pct": round(vol * 100, 1), "vol_model": vol_model, "beta": round(beta, 2),
                "mc": mc, "p_outperform": float(ml_row["p_outperform"]) if ml_row is not None and bool(ml_row["validated"]) else None,
                "drivers": ml_row["drivers"] if ml_row is not None else [],
                "model": {"name": ml_row["model"] if ml_row is not None else None,
                          "validated": bool(ml_row["validated"]) if ml_row is not None else False,
                          "mean_ic": ml_row["mean_ic"] if ml_row is not None else None,
                          "trained": ml_row["trained"] if ml_row is not None else None},
                "scenarios": {
                    "bear": {"price": round(mc["p10"], 2), "return_pct": round((mc["p10"] / price - 1) * 100, 1),
                             "assumption": "10th percentile of simulated outcomes (weak market / stock-specific shock)"},
                    "base": {"price": round(mc["p50"], 2), "return_pct": round((mc["p50"] / price - 1) * 100, 1),
                             "assumption": "Median outcome with the expected drift and current volatility"},
                    "bull": {"price": round(mc["p90"], 2), "return_pct": round((mc["p90"] / price - 1) * 100, 1),
                             "assumption": "90th percentile (strong market / positive surprise)"},
                },
                "valuation": valuation, "risk": risk, "as_of": as_of,
            }
            rows.append({"symbol": sym, "horizon": horizon, "as_of": as_of, "data": json.dumps(data, default=float)})
            if horizon == "30d":
                mc30 = mc
        try:
            z = zones.compute(m, price, valuation, mc30, metrics.red_flags(m))
            if z:
                zone_rows[sym] = z
        except Exception as e:
            log.warning("zones %s: %s", sym, e)
        mc30 = None
    db.upsert("forecasts", rows)
    if zone_rows:
        zones.save(zone_rows)
    db.upsert("metrics", risk_rows)
    for h in ml.HORIZONS:  # convenience metrics for the screener
        sub = [json.loads(r["data"]) | {"symbol": r["symbol"]} for r in rows if r["horizon"] == h]
        db.upsert("metrics", [{"symbol": s["symbol"], "metric": k, "value": v, "as_of": as_of} for s in sub for k, v in
                              ((f"exp_ret_{h}", s["expected_return_pct"]), (f"p_gain_{h}", s["mc"]["p_gain"] * 100),
                               (f"var95_{h}", s["mc"]["var95_pct"])) if v is not None])
    db.set_meta("forecasts")
    log.info("forecasts: %d rows, ML horizons: %s", len(rows), list(ml_preds))
