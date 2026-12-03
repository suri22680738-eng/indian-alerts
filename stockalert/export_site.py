"""Export the database to static JSON for the GitHub Pages frontend (site/).

The browser never talks to the database - it only reads these files, so no credentials are exposed."""
import json
import logging
import math
import shutil
from datetime import date, datetime, timedelta

import pandas as pd

from . import db, metrics, screener
from .catalog import GLOSSARY, METRIC_GROUPS
from .config import ROOT

log = logging.getLogger("export")
SITE = ROOT / "site"
DATA = SITE / "data"

SUMMARY_COLS = sorted({k for items in METRIC_GROUPS.values() for _, k, _, _ in items} | {
    "price", "ret_1d", "ret_1w", "ret_1m", "ret_3m", "ret_6m", "ret_12m", "mcap_cr", "red_flag_count", "size_bucket",
    "is_financial", "dma50", "dma200", "high_52w", "low_52w", "ttm_revenue_cr", "ttm_profit_cr", "eps_ttm", "bvps",
    "graham_upside_pct", "dcf_upside_pct", "pe_percentile_hist", "pe_5y_p90", "op_margin_q_yoy_bps", "rev_qoq_pct",
    "pat_qoq_pct", "sentiment_30d", "sentiment_90d", "vol_multiple", "deliv_pct", "above_200dma", "promoter_chg_1y",
    "pledge_chg", "insider_net_6m_cr", "gov_exits_1y", "regulatory_events_1y", "rating_downgrades_1y", "in_surveillance",
    "score_quality", "score_growth", "score_value", "score_momentum", "score_safety", "score_governance",
    "score_sentiment", "score_overall", "score_overall_quality", "score_overall_value", "score_overall_growth",
    "score_overall_momentum", "exp_ret_30d", "exp_ret_90d", "p_gain_30d", "p_gain_90d", "var95_30d", "var95_90d",
    "sharpe", "sortino", "max_drawdown_pct", "var95_1d_pct", "cvar95_1d_pct", "beta_1y", "treynor", "information_ratio",
    "ann_vol_pct", "ann_return_pct", "zone_code"})


def _num(v, nd=4):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, nd)


def _records(df, nd=4):
    out = []
    for r in df.to_dict("records"):
        out.append({k: (_num(v, nd) if isinstance(v, (int, float)) and not isinstance(v, bool) else
                        (None if (isinstance(v, float) and math.isnan(v)) else v)) for k, v in r.items()})
    return out


def _strict(o):
    """Browsers reject NaN/Infinity in JSON -> replace them with null, recursively."""
    if isinstance(o, float):
        return None if (math.isnan(o) or math.isinf(o)) else o
    if isinstance(o, dict):
        return {k: _strict(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_strict(v) for v in o]
    return o


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_strict(obj), separators=(",", ":"), ensure_ascii=False, default=str, allow_nan=False),
                    encoding="utf-8")


def export():
    W = metrics.load_wide()
    if W.empty:
        log.warning("no metrics - nothing to export")
        return
    if DATA.exists():
        shutil.rmtree(DATA)
    tracked_wl = db.query("SELECT name, symbol, note, target_price FROM watchlists")

    # ---------- summary: one row per stock (drives dashboard, screener, compare)
    cols = [c for c in SUMMARY_COLS if c in W.columns]
    stocks = []
    for sym, m in W.iterrows():
        row = {"symbol": sym, "name": m.get("name"), "industry": m.get("industry") if isinstance(m.get("industry"), str) else None}
        row.update({c: _num(m.get(c)) for c in cols})
        row["flags"] = metrics.red_flags(m.to_dict())
        stocks.append(row)
    summary = {
        "generated": datetime.now().isoformat(timespec="minutes"),
        "metrics_as_of": db.get_meta("metrics"),
        "freshness": dict(db.query("SELECT key, value FROM meta WHERE key NOT LIKE 'screen:%'").values.tolist()),
        "stocks": stocks,
        "watchlists": _records(tracked_wl),
        "aliases": screener.ALIASES,
        "presets": screener.PRESETS,
        "metric_groups": {g: [[lab, k, d, s] for lab, k, d, s in items] for g, items in METRIC_GROUPS.items()},
        "profiles": metrics.PROFILES,
        "glossary": GLOSSARY,
    }
    _write(DATA / "summary.json", summary)

    # ---------- alerts (last 30 days) + outcome stats
    al = db.query("""SELECT id, symbol, rule, category, priority, title, why, numbers, source, created_at, ret_1d, ret_1m, ret_3m
                     FROM alerts WHERE created_at >= date('now','-30 days') ORDER BY id DESC""")
    al["numbers"] = al.numbers.map(lambda s: json.loads(s) if s else {})
    allal = db.query("SELECT rule, ret_1d, ret_1m, ret_3m FROM alerts WHERE ret_1d IS NOT NULL")
    outcomes = []
    if len(allal):
        g = allal.groupby("rule")
        outcomes = _records(pd.DataFrame({"rule": g.size().index, "count": g.size().values,
                                          "ret_1d": g.ret_1d.mean().values, "ret_1m": g.ret_1m.mean().values,
                                          "ret_3m": g.ret_3m.mean().values}), 2)
    _write(DATA / "alerts.json", {"alerts": _records(al, 2), "outcomes": outcomes})

    # ---------- calendar
    bm = db.query("SELECT date, symbol, purpose, description FROM board_meetings WHERE date >= date('now','-1 day') ORDER BY date")
    ca = db.query("SELECT ex_date, record_date, symbol, subject FROM corporate_actions WHERE ex_date >= date('now','-1 day') ORDER BY ex_date")
    uni = set(W.index)
    _write(DATA / "calendar.json", {"meetings": _records(bm[bm.symbol.isin(uni)]),
                                    "actions": _records(ca[ca.symbol.isin(uni)])})

    # ---------- per-stock detail files
    since = (date.today() - timedelta(days=760)).isoformat()
    px_all = db.query("SELECT symbol, date, open, high, low, close, volume, deliv_pct FROM prices_daily ORDER BY date")
    full_by = dict(tuple(px_all.groupby("symbol")))
    px_by = {k: v[v.date >= since] for k, v in full_by.items()}
    nifty = px_by.get("^NIFTY50")
    fin = metrics.load_financials()
    fin_by = dict(tuple(fin.groupby("symbol")))
    groups = {
        "shareholding": ("SELECT symbol, date, promoter_pct, public_pct FROM shareholding", "date"),
        "pledges": ("SELECT symbol, broadcast, shp_date, promoter_pct, pledged_of_promoter, pledged_of_total FROM pledges", "broadcast"),
        "insider": ("SELECT symbol, trade_date, person, category, side, qty, value, mode FROM insider_trades", "trade_date"),
        "deals": ("SELECT symbol, date, kind, client, side, qty, price FROM deals", "date"),
        "ratings": ("SELECT symbol, date, agency, rating, action, outlook FROM credit_ratings WHERE symbol IS NOT NULL", "date"),
        "announcements": ("SELECT symbol, dt, category, event_type, sentiment, text, ai_summary, attachment FROM announcements WHERE dt >= date('now','-180 days')", "dt"),
        "news": ("SELECT symbol, published, source, title, event_type, sentiment, ai_summary, link FROM news WHERE symbol IS NOT NULL AND published >= date('now','-90 days')", "published"),
        "alerts": ("SELECT symbol, priority, category, title, why, created_at, source FROM alerts WHERE created_at >= date('now','-180 days')", "created_at"),
    }
    side = {}
    for name, (sql, order) in groups.items():
        d = db.query(sql)
        d = d[d.symbol.isin(uni)].sort_values(order, ascending=name == "shareholding")
        side[name] = dict(tuple(d.groupby("symbol")))
    fc = db.query("SELECT symbol, horizon, data FROM forecasts")
    fc_by = {}
    for r in fc.itertuples(index=False):
        fc_by.setdefault(r.symbol, {})[r.horizon] = json.loads(r.data)
    notes = db.query("SELECT symbol, note, watch, generated_at, model FROM ai_notes")
    notes_by = {r["symbol"]: r for r in _records(notes)}
    zq = db.query("SELECT symbol, data FROM zones")
    zones_by = {r.symbol: json.loads(r.data) for r in zq.itertuples(index=False)}
    limits = {"insider": 30, "deals": 20, "ratings": 15, "announcements": 40, "news": 40, "alerts": 30, "pledges": 12}

    for sym in W.index:
        p = px_by.get(sym)
        detail = {"symbol": sym}
        if p is not None:
            detail["prices"] = [[r.date, _num(r.open, 2), _num(r.high, 2), _num(r.low, 2), _num(r.close, 2),
                                 _num(r.volume, 0), _num(r.deliv_pct, 1)] for r in p.itertuples(index=False)]
        f = fin_by.get(sym)
        if f is not None:
            for freq in ("A", "Q", "QN"):
                P = metrics._pivot(f, freq)
                if len(P):
                    detail[f"fin_{freq}"] = {"periods": list(P.index),
                                             "items": {c: [_num(v, 2) for v in P[c].tolist()] for c in P.columns}}
            A = metrics._pivot(f, "A")
            if p is not None and len(A) and "net_income" in A and "shares" in A:
                eps = (A["net_income"] / A["shares"]).dropna()
                eps.index = pd.to_datetime(eps.index) + pd.Timedelta(days=60)
                allpx = full_by.get(sym) if len(eps) else None
                if allpx is not None and len(allpx):
                    mp = allpx.set_index(pd.to_datetime(allpx.date)).close.resample("ME").last().dropna()
                    band = []
                    for d, c in mp.items():
                        k = eps[eps.index <= d]
                        if len(k) and k.iloc[-1] > 0:
                            band.append([d.date().isoformat(), _num(c / k.iloc[-1], 2)])
                    detail["pe_band"] = band
        for name in groups:
            g = side[name].get(sym)
            if g is not None and len(g):
                detail[name] = _records(g.drop(columns="symbol").head(limits.get(name, 100)), 3)
        if sym in fc_by:
            detail["forecast"] = fc_by[sym]
        if sym in notes_by:
            detail["ai_note"] = notes_by[sym]
        if sym in zones_by:  # neutral wording only (public site)
            detail["zones"] = zones_by[sym]
        _write(DATA / "stocks" / f"{sym}.json", detail)
    mp = db.query("SELECT horizon, model, run_at, chosen, validated, data FROM model_perf")
    models = {}
    for r in mp.itertuples(index=False):
        models.setdefault(r.horizon, {})[r.model] = dict(json.loads(r.data), chosen=bool(r.chosen), validated=bool(r.validated), run_at=r.run_at)
    _write(DATA / "models.json", {"horizons": models, "trained": db.get_meta("ml_trained"), "forecasts_as_of": db.get_meta("forecasts")})
    if nifty is not None:
        _write(DATA / "nifty.json", [[r.date, _num(r.close, 2)] for r in nifty.itertuples(index=False)])
    size = sum(f.stat().st_size for f in DATA.rglob("*.json")) / 1e6
    log.info("site export: %d stocks, %.1f MB", len(W), size)
