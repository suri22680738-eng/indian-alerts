"""Alert engine (Section 5): every rule returns explainable alerts (what happened, why it matters, the numbers,
source link). Alerts are de-duplicated by a key so each event fires once."""
import json
import logging
from datetime import date, datetime, timedelta

import pandas as pd

from . import db, metrics, nlp, screener
from .config import load_rules

log = logging.getLogger("alerts")
PRI_ORDER = {"P1": 1, "P2": 2, "P3": 3}


def _a(key, sym, rule, cat, title, why, numbers=None, source=None):
    return {"dedup_key": f"{rule}|{key}", "symbol": sym, "rule": rule, "category": cat, "title": title, "why": why,
            "numbers": json.dumps({k: (round(v, 2) if isinstance(v, float) else v) for k, v in (numbers or {}).items()}),
            "source": source}


def _f(v, d=1, suffix=""):
    return "n/a" if v is None or pd.isna(v) else f"{v:,.{d}f}{suffix}"


def _recent(col, days):
    return (date.today() - timedelta(days=days)).isoformat()


# ---------------------------------------------------------------- rules
def results_rules(W, R):
    out = []
    ann = db.query("SELECT seq_id, symbol, dt, category, text, attachment FROM announcements WHERE event_type='results' AND dt >= ?",
                   (_recent("dt", 3),))
    for a in ann.itertuples(index=False):
        if a.symbol not in W.index:
            continue
        m = W.loc[a.symbol]
        if R["results_filed"]["enabled"]:
            out.append(_a(a.seq_id, a.symbol, "results_filed", "Results", f"{a.symbol}: quarterly results filed",
                          f"Sales {_f(m.get('rev_yoy_q_pct'), 1, '%')} YoY, PAT {_f(m.get('pat_yoy_q_pct'), 1, '%')} YoY, "
                          f"Sales {_f(m.get('rev_qoq_pct'), 1, '%')} QoQ. {a.text[:200]}",
                          {"rev_yoy_q_pct": m.get("rev_yoy_q_pct"), "pat_yoy_q_pct": m.get("pat_yoy_q_pct")}, a.attachment))
    lq_cut = float((date.today() - timedelta(days=120)).strftime("%Y%m%d"))
    for s, m in W.iterrows():
        lq = m.get("last_quarter")
        if pd.isna(lq) or lq < lq_cut:
            continue
        q = str(int(lq))
        r = R["earnings_surprise"]
        if r["enabled"]:
            for label, act, trend in (("PAT", "pat_yoy_q_pct", "profit_cagr_3y_pct"), ("Revenue", "rev_yoy_q_pct", "rev_cagr_3y_pct")):
                a_, t_ = m.get(act), m.get(trend)
                if pd.notna(a_) and pd.notna(t_) and abs(a_ - t_) > r["deviation_pct"]:
                    beat = a_ > t_
                    out.append(_a(f"{s}|{q}|{label}", s, "earnings_surprise", "Results",
                                  f"{s}: {label} {'beat' if beat else 'missed'} its own trend",
                                  f"{label} grew {_f(a_, 1, '%')} YoY vs a 3-yr trend of {_f(t_, 1, '%')} - "
                                  f"{'positive' if beat else 'negative'} surprise of {abs(a_ - t_):.0f} pts.",
                                  {act: a_, trend: t_}))
                    break
        r = R["margin_change"]
        bps = m.get("op_margin_q_yoy_bps")
        if r["enabled"] and pd.notna(bps) and abs(bps) > r["bps"]:
            out.append(_a(f"{s}|{q}", s, "margin_change", "Results",
                          f"{s}: operating margin {'expanded' if bps > 0 else 'contracted'} {abs(bps):.0f} bps YoY",
                          f"Quarterly operating margin now {_f(m.get('op_margin_q_pct'), 1, '%')}; changes > {r['bps']} bps signal pricing power or cost pressure.",
                          {"op_margin_q_pct": m.get("op_margin_q_pct"), "bps": bps}))
    r = R["results_upcoming"]
    if r["enabled"]:
        bm = db.query("""SELECT symbol, date, purpose, description FROM board_meetings WHERE date BETWEEN date('now') AND date('now', ?)
                         AND (purpose LIKE '%Result%' OR description LIKE '%Result%')""", (f"+{r['days']} days",))
        for b in bm.itertuples(index=False):
            if b.symbol in W.index:
                out.append(_a(f"{b.symbol}|{b.date}", b.symbol, "results_upcoming", "Results",
                              f"{b.symbol}: results board meeting on {b.date}", (b.description or b.purpose or "")[:250]))
    return out


def fundamental_rules(W, R):
    out = []
    for s, m in W.iterrows():
        fy = m.get("last_fy")
        fy = str(int(fy)) if pd.notna(fy) else "na"
        r = R["quality_improving"]
        if r["enabled"]:
            h_p = metrics.history_metric(s, "piotroski", 40)
            h_r = metrics.history_metric(s, "roce_pct", 40)
            p_now, r_now = m.get("piotroski"), m.get("roce_pct")
            if pd.notna(p_now) and p_now >= r["piotroski_min"] and len(h_p) and h_p.value.iloc[0] < r["piotroski_min"]:
                out.append(_a(f"{s}|{fy}|pio", s, "quality_improving", "Fundamentals", f"{s}: Piotroski F-score rose to {p_now:.0f}",
                              "F-score >= 7 means profitability, leverage, liquidity and efficiency are improving together.",
                              {"piotroski": p_now, "before": h_p.value.iloc[0]}))
            if pd.notna(r_now) and r_now >= r["roce_cross"] and len(h_r) and h_r.value.iloc[0] < r["roce_cross"]:
                out.append(_a(f"{s}|{fy}|roce", s, "quality_improving", "Fundamentals", f"{s}: ROCE crossed {r['roce_cross']}%",
                              f"ROCE is now {r_now:.1f}% (was {h_r.value.iloc[0]:.1f}%).", {"roce_pct": r_now}))
        r = R["cashflow_divergence"]
        if r["enabled"] and (m.get("pat_up_cfo_down_2y") == 1 or (pd.notna(m.get("cfo_pat_2y_max")) and m.get("cfo_pat_2y_max") < r["cfo_pat_min"])):
            out.append(_a(f"{s}|{fy}", s, "cashflow_divergence", "Fundamentals", f"{s}: profits not converting to cash",
                          f"CFO/PAT {_f(m.get('cfo_pat'), 2)} (2-yr best {_f(m.get('cfo_pat_2y_max'), 2)}). Reported profit without "
                          "cash is a classic early warning of aggressive accounting or working-capital stress.",
                          {"cfo_pat": m.get("cfo_pat"), "cfo_cr": m.get("cfo_cr")}))
        r = R["leverage_rising"]
        de, de0, icr = m.get("debt_equity"), m.get("debt_equity_prev"), m.get("interest_coverage")
        if r["enabled"] and ((pd.notna(de) and pd.notna(de0) and de - de0 > r["de_increase"]) or (pd.notna(icr) and icr < r["icr_min"])):
            out.append(_a(f"{s}|{fy}", s, "leverage_rising", "Fundamentals", f"{s}: leverage rising / weak interest cover",
                          f"Debt/Equity {_f(de0, 2)} -> {_f(de, 2)}; interest coverage {_f(icr, 1)}x.",
                          {"debt_equity": de, "debt_equity_prev": de0, "interest_coverage": icr}))
        r = R["working_capital_stress"]
        dd, idd = m.get("debtor_days_chg_pct"), m.get("inventory_days_chg_pct")
        if r["enabled"] and ((pd.notna(dd) and dd > r["days_increase_pct"]) or (pd.notna(idd) and idd > r["days_increase_pct"])):
            out.append(_a(f"{s}|{fy}", s, "working_capital_stress", "Fundamentals", f"{s}: working capital stretching",
                          f"Debtor days {_f(m.get('debtor_days'), 0)} ({_f(dd, 0, '%')} YoY), inventory days {_f(m.get('inventory_days'), 0)} ({_f(idd, 0, '%')} YoY).",
                          {"debtor_days": m.get("debtor_days"), "inventory_days": m.get("inventory_days")}))
        r = R["distress_risk"]
        z = m.get("altman_z_em")
        if r["enabled"] and pd.notna(z) and z < r["altman_em_distress"]:
            out.append(_a(f"{s}|{fy}", s, "distress_risk", "Fundamentals", f"{s}: Altman Z (EM) in distress zone ({z:.2f})",
                          "Below 4.15 on the emerging-market Altman scale indicates elevated bankruptcy risk.", {"altman_z_em": z}))
    return out


def valuation_rules(W, R):
    out, month = [], date.today().strftime("%Y-%m")
    for s, m in W.iterrows():
        r = R["undervalued_history"]
        pvm, q = m.get("pe_vs_median_pct"), m.get("score_quality")
        if r["enabled"] and pd.notna(pvm) and pvm < -r["discount_pct"] and pd.notna(q) and q >= r["min_quality"]:
            out.append(_a(f"{s}|{month}", s, "undervalued_history", "Valuation", f"{s}: P/E {abs(pvm):.0f}% below its 5-yr median",
                          f"P/E {_f(m.get('pe'))} vs 5-yr median {_f(m.get('pe_5y_median'))}, while quality score holds at {q:.0f}.",
                          {"pe": m.get("pe"), "pe_5y_median": m.get("pe_5y_median"), "score_quality": q}))
        r = R["overvalued"]
        pe, p90, peg = m.get("pe"), m.get("pe_5y_p90"), m.get("peg")
        above_median = pd.notna(pe) and pd.notna(m.get("pe_5y_median")) and pe > m.get("pe_5y_median")
        if r["enabled"] and ((pd.notna(pe) and pd.notna(p90) and pe > p90) or (pd.notna(peg) and peg > r["peg_max"] and above_median)):
            out.append(_a(f"{s}|{month}", s, "overvalued", "Valuation", f"{s}: valuation stretched",
                          f"P/E {_f(pe)} vs 5-yr 90th percentile {_f(p90)}; PEG {_f(peg, 2)}.", {"pe": pe, "pe_5y_p90": p90, "peg": peg}))
        r = R["fair_value_gap"]
        up = m.get("dcf_upside_pct")
        g_up = m.get("graham_upside_pct")
        best = max([v for v in (up, g_up) if pd.notna(v)], default=None)
        if r["enabled"] and best is not None and best > r["margin_of_safety_pct"] and (m.get("score_quality") or 0) >= 50:
            out.append(_a(f"{s}|{month}", s, "fair_value_gap", "Valuation", f"{s}: price {best:.0f}% below estimated fair value",
                          f"DCF value {_f(m.get('dcf_value'))} ({_f(up, 0, '%')} upside), Graham number {_f(m.get('graham_number'))} "
                          f"({_f(g_up, 0, '%')}). Market implies {_f(m.get('implied_growth_pct'), 1, '%')} FCF growth.",
                          {"price": m.get("price"), "dcf_value": m.get("dcf_value"), "graham_number": m.get("graham_number")}))
    return out


def ownership_rules(W, R):
    out = []
    r = R["promoter_change"]
    if r["enabled"]:
        sh = db.query("SELECT symbol, date, promoter_pct, broadcast FROM shareholding ORDER BY symbol, date")
        sh["d"] = pd.to_datetime(sh.date, errors="coerce")
        for s, g in sh.sort_values("d").groupby("symbol"):
            if s not in W.index or len(g) < 2:
                continue
            last, prev = g.iloc[-1], g.iloc[-2]
            if str(last.broadcast or last.date) < _recent("", 45):
                continue
            chg = (last.promoter_pct or 0) - (prev.promoter_pct or 0)
            if abs(chg) > r["pct_points"]:
                out.append(_a(f"{s}|{last.date}", s, "promoter_change", "Ownership",
                              f"{s}: promoter holding {'up' if chg > 0 else 'down'} {abs(chg):.2f} pts",
                              f"Promoter stake {prev.promoter_pct:.2f}% -> {last.promoter_pct:.2f}% (quarter ended {last.date}).",
                              {"promoter_pct": last.promoter_pct, "change": chg}))
    r = R["pledge_change"]
    if r["enabled"]:
        pl = db.query("SELECT symbol, shp_date, broadcast, pledged_of_promoter FROM pledges ORDER BY broadcast")
        for s, g in pl.groupby("symbol"):
            if s not in W.index or len(g) < 2:
                continue  # need a previous disclosure to call it "created/increased"
            last = g.iloc[-1]
            if str(last.broadcast) < _recent("", 10):
                continue
            prev = g.iloc[-2].pledged_of_promoter if len(g) > 1 else 0
            chg = (last.pledged_of_promoter or 0) - (prev or 0)
            if (prev or 0) == 0 and (last.pledged_of_promoter or 0) > 0 or chg > r["pct_points"]:
                out.append(_a(f"{s}|{last.broadcast}", s, "pledge_change", "Ownership", f"{s}: promoter pledge created/increased",
                              f"Pledged {last.pledged_of_promoter:.2f}% of promoter shares (was {prev or 0:.2f}%). Pledges can force selling if the price falls.",
                              {"pledged_of_promoter": last.pledged_of_promoter, "prev": prev}))
    r = R["insider_buying_cluster"]
    if r["enabled"]:
        it = db.query("SELECT symbol, person, side, value FROM insider_trades WHERE trade_date >= ? AND side='BUY'",
                      (_recent("", r["days"]),))
        for s, g in it.groupby("symbol"):
            if s not in W.index:
                continue
            n, val = g.person.nunique(), g.value.fillna(0).sum() / 1e7
            if n >= r["min_insiders"] or val >= r["min_value_cr"]:
                wk = date.today().strftime("%Y-W%W")
                out.append(_a(f"{s}|{wk}", s, "insider_buying_cluster", "Ownership", f"{s}: insider buying cluster",
                              f"{n} insiders bought Rs {val:.2f} Cr in the last {r['days']} days: {', '.join(g.person.unique()[:4])}.",
                              {"insiders": n, "value_cr": val}))
    r = R["bulk_block_deal"]
    if r["enabled"]:
        dl = db.query("SELECT * FROM deals WHERE date >= ?", (_recent("", 3),))
        for d in dl.itertuples(index=False):
            if d.symbol not in W.index:
                continue
            sh = W.loc[d.symbol].get("shares")
            pct = (d.qty / sh * 100) if (sh and pd.notna(sh) and d.qty) else None
            if pct is not None and pct >= r["pct_equity"]:
                out.append(_a(f"{d.symbol}|{d.date}|{d.client}|{d.side}|{d.qty}", d.symbol, "bulk_block_deal", "Ownership",
                              f"{d.symbol}: {d.kind.lower()} deal - {d.client} {d.side} {pct:.2f}% of equity",
                              f"{d.qty:,.0f} shares @ Rs {d.price:,.2f} (~Rs {d.qty * d.price / 1e7:,.1f} Cr) on {d.date}.",
                              {"pct_equity": pct, "price": d.price}))
    return out


EVENT_TITLES = {
    "governance_exit": ("governance_exit", "Governance", "auditor / KMP exit"),
    "regulatory": ("regulatory_action", "Governance", "regulatory action"),
    "dilution": ("dilution", "Governance", "equity dilution"),
    "mna": ("mna", "Corporate action", "M&A / demerger / delisting"),
    "corporate_action": ("corporate_action", "Corporate action", "corporate action"),
    "order_win": ("order_win", "Business events", "order win"),
    "capex": ("capex_plan", "Business events", "capex / capacity expansion"),
    "disruption": ("disruption", "Business events", "operational disruption"),
    "litigation": ("litigation", "Business events", "litigation / penalty"),
    "positive_catalyst": ("positive_catalyst", "News", "positive catalyst"),
}
WHY = {
    "governance_exit": "Exits of auditors or key managers can precede accounting or governance problems.",
    "regulatory_action": "Regulatory actions can lead to penalties, restatements or trading restrictions.",
    "dilution": "New shares reduce existing holders' ownership and EPS unless the money earns a high return.",
    "mna": "M&A, demergers and delisting offers can change the value of the business materially.",
    "corporate_action": "Check the record date if you want to be eligible.",
    "order_win": "Large orders relative to revenue improve revenue visibility.",
    "capex_plan": "Capex drives future capacity and growth but consumes cash.",
    "disruption": "Operational disruptions can hit revenue and margins in the coming quarter.",
    "litigation": "Material litigation or penalties may lead to cash outflow or provisions.",
    "positive_catalyst": "Policy benefits, approvals and contracts can improve the growth outlook.",
}


def event_rules(W, R):
    out = []
    ttm = {s: (W.loc[s].get("ttm_revenue_cr") or 0) * 1e7 for s in W.index}
    ann = db.query("SELECT seq_id, symbol, dt, category, text, attachment, event_type, materiality, ai_summary FROM announcements WHERE dt >= ?",
                   (_recent("", 3),))
    for a in ann.itertuples(index=False):
        if a.symbol not in W.index or a.event_type not in EVENT_TITLES:
            continue
        rule, cat, label = EVENT_TITLES[a.event_type]
        if not R.get(rule, {}).get("enabled"):
            continue
        nums = {}
        if rule == "order_win":
            amt = nlp.amount_rs(a.text)
            pct = amt / ttm[a.symbol] * 100 if (amt and ttm.get(a.symbol)) else None
            if pct is None or pct < R[rule]["pct_ttm_revenue"]:
                continue
            nums = {"order_cr": amt / 1e7, "pct_ttm_revenue": pct}
        if rule == "dilution" and not any(k in (a.text or "").lower() for k in ("preferential", "qip", "qualified institution", "warrant", "rights")):
            continue
        title = f"{a.symbol}: {label} - {a.category}"
        if a.materiality is not None and a.materiality < 0.1:
            continue  # AI judged it routine / not material
        out.append(_a(a.seq_id, a.symbol, rule, cat, title, f"{(a.ai_summary or a.text or '')[:300]} {WHY.get(rule, '')}", nums, a.attachment))
    r = R["rating_change"]
    if r["enabled"]:
        cr = db.query("SELECT * FROM credit_ratings WHERE date >= ? AND symbol IS NOT NULL", (_recent("", 7),))
        for c in cr.itertuples(index=False):
            act, outl = (c.action or ""), (c.outlook or "")
            if c.symbol not in W.index:
                continue
            routine = any(k in act.lower() for k in ("reaffirm", "new", "assign", "withdraw"))
            if routine and not any(k in outl.lower() for k in ("negative", "watch", "developing")):
                continue  # first-time / reaffirmed ratings are not a change
            out.append(_a(c.app_id, c.symbol, "rating_change", "Credit", f"{c.symbol}: credit rating {act or 'action'} by {c.agency}",
                          f"Rating {c.rating}, outlook {outl or 'n/a'}. Rating changes affect borrowing cost and signal credit health.",
                          {"rating": c.rating, "outlook": outl}))
    r = R["corporate_action"]
    if r["enabled"]:
        ca = db.query("SELECT * FROM corporate_actions WHERE ex_date BETWEEN date('now') AND date('now','+14 days')")
        for c in ca.itertuples(index=False):
            if c.symbol in W.index:
                out.append(_a(f"{c.symbol}|{c.ex_date}|{c.subject}", c.symbol, "corporate_action", "Corporate action",
                              f"{c.symbol}: {c.subject}", f"Ex-date {c.ex_date}, record date {c.record_date}. Buy before the ex-date to be eligible."))
    return out


def news_rules(W, R):
    out = []
    nw = db.query("SELECT * FROM news WHERE symbol IS NOT NULL AND published >= ?", (_recent("", 2),))
    nw = nw[nw.symbol.isin(W.index)]
    # one alert per cluster (de-duplicated across outlets)
    for cl, g in nw[nw.event_type.isin(EVENT_TITLES)].groupby("cluster"):
        g = g.sort_values("materiality", ascending=False)
        top = g.iloc[0]
        rule, cat, label = EVENT_TITLES[top.event_type]
        if not R.get(rule, {}).get("enabled") or top.materiality < 0.4:
            continue
        if rule in ("order_win", "corporate_action", "capex_plan"):
            continue  # rely on exchange filings for these (source of truth)
        if top.symbol not in nlp.link_entities(top.title):
            continue  # company must be the subject of the headline, not a passing mention
        if rule == "dilution" and not any(k in top.title.lower() for k in ("preferential", "qip", "warrant", "rights issue", "fund", "raise")):
            continue
        out.append(_a(f"news|{cl}", top.symbol, rule, "News" if rule == "positive_catalyst" else cat,
                      f"{top.symbol}: {label} in news - {top.title[:120]}",
                      f"{(top.ai_summary + ' ') if isinstance(top.get('ai_summary'), str) and top.ai_summary else ''}"
                      f"{len(g)} article(s) from {', '.join(g.source.unique()[:3])}. {WHY.get(rule, '')}",
                      {"sentiment": top.sentiment, "articles": len(g)}, top.link))
    r = R["negative_news_spike"]
    if r["enabled"]:
        base = db.query("""SELECT symbol, published, sentiment, materiality FROM news WHERE symbol IS NOT NULL AND published >= date('now','-30 days')""")
        base["d"] = pd.to_datetime(base.published, errors="coerce")
        cut = pd.Timestamp.today() - pd.Timedelta(days=2)
        for s, g in base[base.symbol.isin(W.index)].groupby("symbol"):
            rec, old = g[g.d >= cut], g[g.d < cut]
            if len(rec) < r["min_articles"]:
                continue
            wavg = lambda x: (x.sentiment * x.materiality).sum() / x.materiality.sum() if x.materiality.sum() else 0  # noqa
            now_s, base_s = wavg(rec), (wavg(old) if len(old) else 0)
            if now_s - base_s < -r["drop"] and now_s < -0.2:
                out.append(_a(f"{s}|{date.today()}", s, "negative_news_spike", "News", f"{s}: negative news spike",
                              f"Materiality-weighted sentiment {now_s:+.2f} over 2 days vs {base_s:+.2f} 30-day baseline ({len(rec)} articles). "
                              f"Latest: {rec.sort_values('d').iloc[-1].get('published')}", {"sentiment_now": now_s, "baseline": base_s}))
    return out


def price_rules(W, R):
    out, today = [], date.today().isoformat()
    wl = db.query("SELECT name, symbol, target_price FROM watchlists WHERE target_price IS NOT NULL")
    targets = dict(zip(wl.symbol, wl.target_price))
    surv_new = db.query("SELECT * FROM surveillance WHERE first_seen >= ?", (_recent("", 2),))
    for s, m in W.iterrows():
        r = R["price_move"]
        d1, w1 = m.get("ret_1d"), m.get("ret_1w")
        if r["enabled"] and pd.notna(d1) and abs(d1) > r["day_pct"]:
            out.append(_a(f"{s}|{today}|d", s, "price_move", "Price & volume", f"{s}: {'up' if d1 > 0 else 'down'} {abs(d1):.1f}% today",
                          f"Close Rs {_f(m.get('price'), 2)}. Check news/filings for the trigger.", {"ret_1d": d1}))
        elif r["enabled"] and pd.notna(w1) and abs(w1) > r["week_pct"]:
            out.append(_a(f"{s}|{date.today():%Y-W%W}|w", s, "price_move", "Price & volume", f"{s}: {'up' if w1 > 0 else 'down'} {abs(w1):.1f}% this week",
                          f"Close Rs {_f(m.get('price'), 2)}.", {"ret_1w": w1}))
        r = R["volume_spike"]
        vm, dp = m.get("vol_multiple"), m.get("deliv_pct")
        if r["enabled"] and pd.notna(vm) and vm > r["multiple"] and (pd.isna(dp) or dp >= r["min_delivery_pct"]):
            out.append(_a(f"{s}|{today}", s, "volume_spike", "Price & volume", f"{s}: volume {vm:.1f}x the 20-day average",
                          f"Delivery {_f(dp, 1, '%')}. High volume with high delivery suggests genuine accumulation/distribution.",
                          {"vol_multiple": vm, "deliv_pct": dp}))
        r = R["technical_levels"]
        if r["enabled"]:
            if m.get("new_52w_high") == 1:
                out.append(_a(f"{s}|{today}|52h", s, "technical_levels", "Price & volume", f"{s}: new 52-week high", f"Price Rs {_f(m.get('price'), 2)}."))
            if m.get("new_52w_low") == 1:
                out.append(_a(f"{s}|{today}|52l", s, "technical_levels", "Price & volume", f"{s}: new 52-week low", f"Price Rs {_f(m.get('price'), 2)}."))
            if m.get("dma200_cross") in (1, -1):
                up = m.get("dma200_cross") == 1
                out.append(_a(f"{s}|{today}|200", s, "technical_levels", "Price & volume", f"{s}: crossed {'above' if up else 'below'} 200-DMA",
                              f"Price Rs {_f(m.get('price'), 2)} vs 200-DMA {_f(m.get('dma200'), 2)}."))
            t = targets.get(s)
            if t and pd.notna(m.get("price")) and m.get("price") >= t:
                out.append(_a(f"{s}|{t}", s, "technical_levels", "Price & volume", f"{s}: your price target Rs {t:,.2f} hit",
                              f"Price Rs {_f(m.get('price'), 2)}."))
    r = R["surveillance"]
    if r["enabled"]:
        for v in surv_new.itertuples(index=False):
            if v.symbol in W.index:
                out.append(_a(f"{v.symbol}|{v.kind}|{v.stage}", v.symbol, "surveillance", "Price & volume",
                              f"{v.symbol}: placed under {v.kind} ({v.stage})",
                              f"{v.description}. Surveillance brings higher margins/trade-for-trade and often follows abnormal moves."))
    return out


def portfolio_rules(W, R):
    out = []
    pf = db.query("SELECT symbol, qty, avg_price FROM portfolio")
    if pf.empty:
        return out
    pf["price"] = pf.symbol.map(lambda s: W.loc[s].get("price") if s in W.index else None)
    pf["value"] = pf.qty * pf.price.fillna(pf.avg_price)
    tot = pf.value.sum()
    wk = date.today().strftime("%Y-W%W")
    r = R["portfolio_concentration"]
    if r["enabled"] and tot > 0:
        for p in pf.itertuples(index=False):
            w = p.value / tot * 100
            if w > r["stock_pct"]:
                out.append(_a(f"{p.symbol}|{wk}", p.symbol, "portfolio_concentration", "Portfolio",
                              f"{p.symbol} is {w:.0f}% of your portfolio", f"Above your {r['stock_pct']}% single-stock limit.", {"weight_pct": w}))
        pf["industry"] = pf.symbol.map(lambda s: W.loc[s].get("industry") if s in W.index else "Unknown")
        for ind, v in pf.groupby("industry").value.sum().items():
            w = v / tot * 100
            if w > r["sector_pct"]:
                out.append(_a(f"{ind}|{wk}", None, "portfolio_concentration", "Portfolio",
                              f"Sector '{ind}' is {w:.0f}% of your portfolio", f"Above your {r['sector_pct']}% sector limit.", {"weight_pct": w}))
    r = R["thesis_broken"]
    if r["enabled"]:
        p1 = db.query("SELECT symbol, title FROM alerts WHERE priority='P1' AND created_at >= ? AND rule != 'thesis_broken'", (_recent("", 1),))
        for p in pf.itertuples(index=False):
            h = metrics.history_metric(p.symbol, "score_overall", 35)
            now = W.loc[p.symbol].get("score_overall") if p.symbol in W.index else None
            drop = (h.value.iloc[0] - now) if (len(h) and now is not None and pd.notna(now)) else 0
            flags = p1[p1.symbol == p.symbol].title.tolist()
            if drop >= r["score_drop"] or flags:
                why = (f"Overall score fell {drop:.0f} pts in ~30 days. " if drop >= r["score_drop"] else "") + \
                      (f"P1 alert: {flags[0]}" if flags else "")
                out.append(_a(f"{p.symbol}|{date.today()}", p.symbol, "thesis_broken", "Portfolio",
                              f"{p.symbol}: review your investment thesis", why, {"score_drop": drop}))
    return out


def screen_rules(W, R):
    if not R["screen_change"]["enabled"]:
        return []
    out = []
    for name, s, kind in screener.update_saved_screens(W):
        out.append(_a(f"{name}|{s}|{kind}|{date.today()}", s, "screen_change", "Screens",
                      f"{s} {'entered' if kind == 'enter' else 'left'} screen '{name}'",
                      f"The stock {'now meets' if kind == 'enter' else 'no longer meets'} your saved screen criteria."))
    return out


def zone_rules(W, R):
    """Price moved into a different value zone (neutral wording here; buy/sell wording only in private Telegram)."""
    r = R.get("zone_change", {})
    if not r.get("enabled"):
        return []
    z = db.query("SELECT symbol, zone, prev_zone, changed_on, data FROM zones WHERE changed_on = ?", (date.today().isoformat(),))
    if r.get("watchlist_only", True):
        tracked = set(db.query("SELECT symbol FROM watchlists UNION SELECT symbol FROM portfolio").symbol)
        z = z[z.symbol.isin(tracked)]
    out = []
    from .zones import LABELS_PUBLIC
    for row in z.itertuples(index=False):
        if not row.prev_zone or row.zone == "within" and row.prev_zone == "within":
            continue
        d = json.loads(row.data)
        out.append(_a(f"{row.symbol}|{row.changed_on}|{row.zone}", row.symbol, "zone_change", "Valuation",
                      f"{row.symbol}: now {LABELS_PUBLIC[row.zone].lower()} (was {LABELS_PUBLIC.get(row.prev_zone, row.prev_zone).lower()})",
                      " ".join(d.get("reasons", [])[:3]),
                      {"price": d.get("price"), "lower_level": d.get("lower_level"), "upper_level": d.get("upper_level"),
                       "confidence": d.get("confidence")}))
    return out


# ---------------------------------------------------------------- engine
RULE_GROUPS = [results_rules, fundamental_rules, valuation_rules, ownership_rules, event_rules, news_rules,
               price_rules, screen_rules, portfolio_rules, zone_rules]


def run():
    R = load_rules()
    W = metrics.load_wide()
    if W.empty:
        log.warning("no metrics yet - run compute first")
        return []
    fy = db.query("SELECT symbol, MAX(period_end) p FROM financials WHERE freq='A' GROUP BY symbol")
    W["last_fy"] = W.index.map(dict(zip(fy.symbol, fy.p.str.replace("-", "").astype(float))))
    mutes = db.query("SELECT symbol, rule FROM mutes")
    muted = set(zip(mutes.symbol, mutes.rule))
    new = []
    now = datetime.now().isoformat(sep=" ", timespec="seconds")
    for fn in RULE_GROUPS:
        try:
            alerts = fn(W, R)
        except Exception as e:
            log.exception("rule group %s failed: %s", fn.__name__, e)
            continue
        for a in alerts:
            if (a["symbol"], a["rule"]) in muted or ("*", a["rule"]) in muted or (a["symbol"], "*") in muted:
                continue
            a["priority"] = R.get(a["rule"], {}).get("priority", "P3")
            a["created_at"] = now
            a["price_at_alert"] = float(W.loc[a["symbol"]].get("price")) if a["symbol"] in W.index and pd.notna(W.loc[a["symbol"]].get("price")) else None
            new.append(a)
    keys = set(db.insert_new("alerts", new, "dedup_key"))
    inserted, seen = [], set()
    for a in new:
        if a["dedup_key"] in keys and a["dedup_key"] not in seen:
            seen.add(a["dedup_key"])
            inserted.append(a)
    db.set_meta("alerts")
    log.info("alerts: %d evaluated, %d new", len(new), len(inserted))
    return inserted


def update_outcomes():
    """Alert outcome tracking: price move 1 day / 1 month / 3 months after each alert."""
    al = db.query("SELECT id, symbol, created_at, price_at_alert FROM alerts WHERE price_at_alert IS NOT NULL AND (ret_3m IS NULL) AND created_at <= date('now','-1 day')")
    if al.empty:
        return
    px = db.query("SELECT symbol, date, close FROM prices_daily WHERE date > ? ORDER BY date", (al.created_at.min()[:10],))
    by_sym = dict(tuple(px.groupby("symbol")))
    updates = []
    for a in al.itertuples(index=False):
        p = by_sym.get(a.symbol)
        if p is None:
            continue
        p = p[p.date > a.created_at[:10]]
        vals = {col: (float(p.close.iloc[n - 1]) / a.price_at_alert - 1) * 100
                for col, n in (("ret_1d", 1), ("ret_1m", 21), ("ret_3m", 63)) if len(p) >= n}
        if vals:
            updates.append((vals.get("ret_1d"), vals.get("ret_1m"), vals.get("ret_3m"), a.id))
    if updates:
        with db.conn() as c:
            c.executemany("UPDATE alerts SET ret_1d=?, ret_1m=?, ret_3m=? WHERE id=?", updates)
