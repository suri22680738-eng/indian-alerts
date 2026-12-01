"""Indian Stock Intelligence & Alert Platform - Streamlit UI.   Run:  streamlit run app.py"""
import io
import json
from datetime import date

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from stockalert import db, metrics, screener
from stockalert.config import RULES_PATH, load_rules

st.set_page_config(page_title="Stock Intelligence", page_icon="📈", layout="wide")
db.init()
DISCLAIMER = ("Information only — not investment advice. Data from free public sources (NSE, Yahoo Finance, news RSS); "
              "may be delayed, incomplete or mis-parsed. Verify with the source filing before acting.")
PRI_COLOR = {"P1": "🔴", "P2": "🟠", "P3": "🔵"}


# ---------------------------------------------------------------- data
@st.cache_data(ttl=300)
def wide():
    return metrics.load_wide()


@st.cache_data(ttl=300)
def q(sql, params=()):
    return db.query(sql, params)


def clear():
    st.cache_data.clear()


def fmt(v, d=1, suf=""):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    return f"{v:,.{d}f}{suf}"


def tracked():
    return set(q("SELECT symbol FROM watchlists UNION SELECT symbol FROM portfolio").symbol)


W = wide()
if W.empty:
    st.title("📈 Indian Stock Intelligence & Alert Platform")
    st.warning("No data yet. In a terminal run:  `python -m stockalert.cli setup`  (first run downloads 5 years of data).")
    st.stop()

PAGES = ["🏠 Dashboard", "🔎 Stock", "🧮 Screener", "⭐ Watchlists & Portfolio", "🔔 Alerts", "⚖️ Compare",
         "📅 Calendar", "📚 Learn", "🩺 Data health"]
page = st.sidebar.radio("Navigate", PAGES, key="page")
st.sidebar.caption(f"Universe: {len(W)} stocks · metrics as of {db.get_meta('metrics') or '—'}")
st.sidebar.caption(DISCLAIMER)

SYMBOLS = sorted(W.index)


def label(s):
    n = W.loc[s, "name"] if s in W.index and "name" in W else ""
    return f"{s} — {n}" if isinstance(n, str) else s


def alert_cards(df, limit=50):
    if df.empty:
        st.info("No alerts.")
        return
    for a in df.head(limit).itertuples():
        with st.container(border=True):
            st.markdown(f"**{PRI_COLOR.get(a.priority, '')} [{a.priority}] {a.title}**  \n"
                        f"<small>{a.category} · {a.created_at}</small>", unsafe_allow_html=True)
            st.write(a.why)
            nums = json.loads(a.numbers or "{}")
            if nums:
                st.caption(" · ".join(f"{k}: {v}" for k, v in nums.items() if v is not None))
            if a.source:
                st.markdown(f"[Source]({a.source})")


# ---------------------------------------------------------------- pages
def dashboard():
    st.title("🏠 Dashboard")
    tr = tracked()
    c = st.columns(4)
    r1 = W["ret_1d"].dropna() if "ret_1d" in W else pd.Series(dtype=float)
    c[0].metric("Advancers / Decliners", f"{(r1 > 0).sum()} / {(r1 < 0).sum()}")
    c[1].metric("Median move today", fmt(r1.median(), 2, "%"))
    al = q("SELECT * FROM alerts WHERE created_at >= date('now','-1 day') ORDER BY priority, id DESC")
    c[2].metric("P1 alerts (24h)", int((al.priority == "P1").sum()))
    c[3].metric("Above 200-DMA", fmt(W["above_200dma"].mean() * 100 if "above_200dma" in W else None, 0, "%"))

    left, right = st.columns([3, 2])
    with left:
        st.subheader("Today's P1 alerts")
        mine_first = al[al.priority == "P1"].copy()
        mine_first["mine"] = mine_first.symbol.isin(tr)
        alert_cards(mine_first.sort_values("mine", ascending=False), 15)
    with right:
        st.subheader("Watchlist movers")
        if tr:
            mv = W.loc[W.index.isin(tr), ["name", "price", "ret_1d", "ret_1m", "score_overall"]].sort_values("ret_1d")
            st.dataframe(mv, width="stretch", column_config={
                "ret_1d": st.column_config.NumberColumn("1D %", format="%.2f"),
                "ret_1m": st.column_config.NumberColumn("1M %", format="%.1f"),
                "score_overall": st.column_config.ProgressColumn("Score", min_value=0, max_value=100, format="%.0f")})
        else:
            st.info("Add stocks on the Watchlists page.")
        st.subheader("Upcoming results (7 days)")
        up = q("""SELECT symbol, date, purpose FROM board_meetings WHERE date BETWEEN date('now') AND date('now','+7 days')
                  AND (purpose LIKE '%Result%' OR description LIKE '%Result%') ORDER BY date""")
        up = up[up.symbol.isin(W.index)]
        st.dataframe(up, width="stretch", hide_index=True)

    st.subheader("Sector heatmap (1-day move, size = market cap)")
    hm = W.dropna(subset=["mcap_cr", "ret_1d"]).reset_index().rename(columns={"index": "symbol"})
    if len(hm):
        hm["industry"] = hm["industry"].fillna("Other")
        fig = px.treemap(hm, path=["industry", "symbol"], values="mcap_cr", color="ret_1d",
                         color_continuous_scale="RdYlGn", color_continuous_midpoint=0, range_color=[-4, 4])
        fig.update_layout(margin=dict(t=10, l=0, r=0, b=0), height=520)
        st.plotly_chart(fig, width="stretch")


METRIC_GROUPS = {
    "Valuation": [("P/E (TTM)", "pe", 1, ""), ("P/B", "pb", 2, ""), ("EV/EBITDA", "ev_ebitda", 1, ""), ("EV/Sales", "ev_sales", 2, ""),
                  ("PEG", "peg", 2, ""), ("Earnings yield", "earnings_yield_pct", 1, "%"), ("Dividend yield", "dividend_yield_pct", 2, "%"),
                  ("FCF yield", "fcf_yield_pct", 1, "%"), ("P/E 5Y median", "pe_5y_median", 1, ""), ("P/E vs median", "pe_vs_median_pct", 0, "%"),
                  ("Graham number", "graham_number", 0, ""), ("DCF value", "dcf_value", 0, ""), ("Implied FCF growth", "implied_growth_pct", 1, "%")],
    "Profitability": [("ROE", "roe_pct", 1, "%"), ("ROCE", "roce_pct", 1, "%"), ("ROIC", "roic_pct", 1, "%"), ("ROA", "roa_pct", 1, "%"),
                      ("Gross margin", "gross_margin_pct", 1, "%"), ("EBITDA margin", "ebitda_margin_pct", 1, "%"),
                      ("Operating margin", "op_margin_pct", 1, "%"), ("Net margin", "net_margin_pct", 1, "%"), ("OPM std-dev", "op_margin_std", 1, "")],
    "Growth": [("Sales YoY", "rev_growth_yoy_pct", 1, "%"), ("Sales CAGR 3Y", "rev_cagr_3y_pct", 1, "%"), ("Profit CAGR 3Y", "profit_cagr_3y_pct", 1, "%"),
               ("EPS CAGR 3Y", "eps_cagr_3y_pct", 1, "%"), ("Book value CAGR", "bv_cagr_pct", 1, "%"), ("Growth consistency (yrs +)", "growth_consistency", 0, ""),
               ("Sales YoY (last Q)", "rev_yoy_q_pct", 1, "%"), ("PAT YoY (last Q)", "pat_yoy_q_pct", 1, "%")],
    "Health": [("Debt/Equity", "debt_equity", 2, ""), ("Net debt/EBITDA", "net_debt_ebitda", 2, ""), ("Interest coverage", "interest_coverage", 1, "x"),
               ("Current ratio", "current_ratio", 2, ""), ("Quick ratio", "quick_ratio", 2, ""), ("Altman Z (EM)", "altman_z_em", 2, "")],
    "Cash flow": [("CFO (Cr)", "cfo_cr", 0, ""), ("CFO/PAT", "cfo_pat", 2, ""), ("CFO/EBITDA", "cfo_ebitda", 2, ""), ("FCF (Cr)", "fcf_cr", 0, ""),
                  ("Capex intensity", "capex_intensity_pct", 1, "%"), ("Accruals ratio", "accruals_ratio", 3, "")],
    "Efficiency": [("Debtor days", "debtor_days", 0, ""), ("Inventory days", "inventory_days", 0, ""), ("Payable days", "payable_days", 0, ""),
                   ("Cash conversion cycle", "cash_conversion_cycle", 0, ""), ("Asset turnover", "asset_turnover", 2, ""), ("WC / Sales", "wc_to_sales_pct", 1, "%")],
    "Ownership": [("Promoter %", "promoter_pct", 2, "%"), ("Promoter chg QoQ", "promoter_chg_qoq", 2, ""), ("Pledge (% promoter)", "pledge_pct", 2, "%"),
                  ("Insider net 3M (Cr)", "insider_net_3m_cr", 2, ""), ("Insider net 12M (Cr)", "insider_net_12m_cr", 2, ""), ("Share dilution", "dilution_pct", 1, "%")],
    "Market": [("Market cap (Cr)", "mcap_cr", 0, ""), ("ADTV (Cr)", "adtv_cr", 1, ""), ("Delivery % (20D)", "deliv_pct_20d", 1, "%"),
               ("Return 1M", "ret_1m", 1, "%"), ("Return 6M", "ret_6m", 1, "%"), ("Return 12M", "ret_12m", 1, "%"), ("RS vs Nifty 12M", "rs_12m", 1, ""),
               ("From 52W high", "dist_52wh_pct", 1, "%"), ("Volatility", "volatility_pct", 1, "%"), ("Beta", "beta", 2, "")],
    "Models": [("Piotroski F", "piotroski", 0, "/9"), ("Beneish M", "beneish_m", 2, ""), ("Altman Z (EM)", "altman_z_em", 2, ""),
               ("Magic formula rank", "magic_formula_rank", 0, ""), ("Graham criteria", "graham_criteria", 0, "/7")],
    "Banking": [("Gross NPA", "gross_npa_pct", 2, "%"), ("Net NPA", "net_npa_pct", 2, "%"), ("Capital adequacy", "car_pct", 2, "%")],
}


def peer_pct(sym, col):
    ind = W.loc[sym, "industry"]
    peers = W[W.industry == ind][col].dropna() if isinstance(ind, str) else W[col].dropna()
    v = W.loc[sym, col]
    if pd.isna(v) or len(peers) < 3:
        return None
    return (peers < v).mean() * 100


def stock_page():
    st.title("🔎 Stock")
    default = st.session_state.get("symbol", SYMBOLS[0])
    sym = st.selectbox("Company", SYMBOLS, index=SYMBOLS.index(default) if default in SYMBOLS else 0, format_func=label)
    st.session_state["symbol"] = sym
    m = W.loc[sym]
    st.subheader(f"{m.get('name', sym)}  ·  {m.get('industry') or ''}")
    c = st.columns(6)
    c[0].metric("Price", fmt(m.get("price"), 2), fmt(m.get("ret_1d"), 2, "%"))
    c[1].metric("Market cap (Cr)", fmt(m.get("mcap_cr"), 0))
    c[2].metric("P/E", fmt(m.get("pe")))
    c[3].metric("ROCE", fmt(m.get("roce_pct"), 1, "%"))
    c[4].metric("Overall score", fmt(m.get("score_overall"), 0))
    c[5].metric("Red flags", int(m.get("red_flag_count") or 0))
    b1, b2 = st.columns(2)
    if b1.button("⭐ Add to watchlist 'Main'"):
        db.upsert("watchlists", [{"name": "Main", "symbol": sym, "note": "", "target_price": None}])
        clear()
        st.success("Added")

    tabs = st.tabs(["Chart", "Scores & ratios", "Financials", "Ownership", "News & filings", "Valuation", "Peers", "Alerts"])
    with tabs[0]:
        pxd = q("SELECT date, open, high, low, close, volume, deliv_pct FROM prices_daily WHERE symbol=? ORDER BY date", (sym,))
        rng = st.radio("Range", ["6M", "1Y", "3Y", "5Y"], index=1, horizontal=True)
        n = {"6M": 126, "1Y": 252, "3Y": 756, "5Y": 1260}[rng]
        pxd["dma50"], pxd["dma200"] = pxd.close.rolling(50).mean(), pxd.close.rolling(200).mean()
        d = pxd.tail(n)
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.75, 0.25], vertical_spacing=0.03)
        fig.add_trace(go.Candlestick(x=d.date, open=d.open, high=d.high, low=d.low, close=d.close, name="Price"), 1, 1)
        fig.add_trace(go.Scatter(x=d.date, y=d.dma50, name="50-DMA", line=dict(width=1)), 1, 1)
        fig.add_trace(go.Scatter(x=d.date, y=d.dma200, name="200-DMA", line=dict(width=1)), 1, 1)
        fig.add_trace(go.Bar(x=d.date, y=d.volume, name="Volume", marker_color="#8899aa"), 2, 1)
        fig.update_layout(height=560, xaxis_rangeslider_visible=False, margin=dict(t=10, b=10), legend=dict(orientation="h"))
        st.plotly_chart(fig, width="stretch")
    with tabs[1]:
        sc = {k.replace("score_", "").title(): m.get(k) for k in ["score_quality", "score_growth", "score_value", "score_momentum",
                                                                  "score_safety", "score_governance", "score_sentiment"]}
        scd = pd.DataFrame({"Score": sc}).dropna()
        st.plotly_chart(px.bar(scd, x="Score", y=scd.index, orientation="h", range_x=[0, 100], height=280,
                               color="Score", color_continuous_scale="RdYlGn", range_color=[0, 100]).update_layout(
            margin=dict(t=10, b=10), yaxis_title=None, coloraxis_showscale=False), width="stretch")
        st.caption("Scores are 0–100 percentiles versus industry peers (whole universe if < 8 peers). Each score is built from the metrics below.")
        prof = st.selectbox("Blend profile", list(metrics.PROFILES))
        st.metric(f"Overall ({prof})", fmt(m.get("score_overall_" + prof.split()[0].lower()), 0))
        flags = metrics.red_flags(m.to_dict())
        if flags:
            st.error("**Red flags**\n\n" + "\n".join(f"- {f}" for f in flags))
        else:
            st.success("No red flags detected by the automated checks.")
        cols = st.columns(2)
        for i, (grp, items) in enumerate(METRIC_GROUPS.items()):
            rows = [(lab, fmt(m.get(k), d, s), fmt(peer_pct(sym, k), 0) if k in W else "—") for lab, k, d, s in items
                    if k in W and pd.notna(m.get(k))]
            if rows:
                with cols[i % 2]:
                    st.markdown(f"**{grp}**")
                    st.dataframe(pd.DataFrame(rows, columns=["Metric", "Value", "Peer pctile"]), hide_index=True, width="stretch")
    with tabs[2]:
        fin = metrics.load_financials()
        fin = fin[fin.symbol == sym]
        for freq, title in (("A", "Annual (Yahoo Finance, Rs Cr)"), ("Q", "Quarterly (Yahoo Finance, Rs Cr)"), ("QN", "Quarterly — NSE XBRL filings (Rs Cr)")):
            P = metrics._pivot(fin, freq)
            if P.empty:
                continue
            P = P.T
            money = ~P.index.isin(["eps", "shares", "gross_npa_pct", "net_npa_pct", "car_pct"])
            P.loc[money] = P.loc[money] / 1e7
            if "shares" in P.index:
                P.loc["shares"] = P.loc["shares"] / 1e7
            st.markdown(f"**{title}**")
            st.dataframe(P.round(2), width="stretch")
        st.caption("Values are versioned point-in-time; restatements are stored as new versions, the latest is shown.")
    with tabs[3]:
        sh = q("SELECT date, promoter_pct, public_pct FROM shareholding WHERE symbol=? ORDER BY date", (sym,))
        if len(sh):
            sh["d"] = pd.to_datetime(sh.date, errors="coerce")
            st.plotly_chart(px.line(sh.sort_values("d"), x="d", y="promoter_pct", markers=True, title="Promoter holding %", height=320),
                            width="stretch")
        pl = q("SELECT shp_date, broadcast, promoter_pct, pledged_of_promoter, pledged_of_total FROM pledges WHERE symbol=? ORDER BY broadcast DESC", (sym,))
        st.markdown("**Promoter pledge disclosures**")
        st.dataframe(pl, hide_index=True, width="stretch")
        st.markdown("**Insider (PIT) trades**")
        st.dataframe(q("SELECT trade_date, person, category, side, qty, value, mode FROM insider_trades WHERE symbol=? ORDER BY trade_date DESC", (sym,)),
                     hide_index=True, width="stretch")
        st.markdown("**SAST disclosures**")
        st.dataframe(q("SELECT date, acquirer, kind, promoter, pct_change, pct_after FROM sast WHERE symbol=? ORDER BY date DESC", (sym,)),
                     hide_index=True, width="stretch")
        st.markdown("**Bulk / block deals**")
        st.dataframe(q("SELECT date, kind, client, side, qty, price FROM deals WHERE symbol=? ORDER BY date DESC", (sym,)), hide_index=True, width="stretch")
    with tabs[4]:
        a, b = st.columns(2)
        with a:
            st.markdown("**Exchange announcements**")
            ann = q("SELECT dt, category, event_type, sentiment, text, attachment FROM announcements WHERE symbol=? ORDER BY dt DESC LIMIT 100", (sym,))
            st.dataframe(ann, hide_index=True, width="stretch",
                         column_config={"attachment": st.column_config.LinkColumn("PDF", display_text="open")})
            if not len(ann):
                st.caption("Announcements are collected from the day you start running the tool (7 days back on setup).")
        with b:
            st.markdown("**News**")
            nw = q("SELECT published, source, title, event_type, sentiment, link FROM news WHERE symbol=? ORDER BY published DESC LIMIT 100", (sym,))
            st.dataframe(nw, hide_index=True, width="stretch", column_config={"link": st.column_config.LinkColumn("Link", display_text="open")})
        cr = q("SELECT date, agency, rating, action, outlook FROM credit_ratings WHERE symbol=? ORDER BY date DESC", (sym,))
        if len(cr):
            st.markdown("**Credit ratings**")
            st.dataframe(cr, hide_index=True, width="stretch")
    with tabs[5]:
        c = st.columns(4)
        c[0].metric("P/E now", fmt(m.get("pe")))
        c[1].metric("5Y median P/E", fmt(m.get("pe_5y_median")))
        c[2].metric("Percentile in own history", fmt(m.get("pe_percentile_hist"), 0, "%"))
        c[3].metric("Implied FCF growth", fmt(m.get("implied_growth_pct"), 1, "%"))
        fin = metrics.load_financials()
        A = metrics._pivot(fin[fin.symbol == sym], "A")
        pxd = q("SELECT date, close FROM prices_daily WHERE symbol=? ORDER BY date", (sym,))
        if len(A) and "net_income" in A and "shares" in A and len(pxd):
            eps = (A["net_income"] / A["shares"]).dropna()
            eps.index = pd.to_datetime(eps.index) + pd.Timedelta(days=60)
            mp = pxd.set_index(pd.to_datetime(pxd.date)).close.resample("ME").last().dropna()
            band = pd.DataFrame({"pe": [p / eps[eps.index <= d].iloc[-1] if len(eps[eps.index <= d]) and eps[eps.index <= d].iloc[-1] > 0 else None
                                        for d, p in mp.items()]}, index=mp.index).dropna()
            if len(band):
                fig = px.line(band, y="pe", title="Historical P/E band (monthly price ÷ last reported annual EPS)", height=340)
                fig.add_hline(y=band.pe.median(), line_dash="dash", annotation_text="median")
                st.plotly_chart(fig, width="stretch")
        st.markdown(f"**Graham number:** {fmt(m.get('graham_number'), 0)} ({fmt(m.get('graham_upside_pct'), 0, '%')} vs price) · "
                    f"**DCF value** (10y fade, 12% discount, 5% terminal): {fmt(m.get('dcf_value'), 0)} ({fmt(m.get('dcf_upside_pct'), 0, '%')})")
        st.caption("Simple, transparent models — use as a sanity check, not a target price.")
    with tabs[6]:
        ind = m.get("industry")
        peers = W[W.industry == ind] if isinstance(ind, str) else W
        cols = ["name", "mcap_cr", "pe", "pb", "roce_pct", "roe_pct", "rev_cagr_3y_pct", "debt_equity", "score_quality", "score_value", "score_overall"]
        st.dataframe(peers.reindex(columns=cols).sort_values("mcap_cr", ascending=False).head(25).round(1), width="stretch")
    with tabs[7]:
        alert_cards(q("SELECT * FROM alerts WHERE symbol=? ORDER BY id DESC LIMIT 50", (sym,)))


def screener_page():
    st.title("🧮 Screener")
    presets = {"(custom)": ""} | screener.PRESETS
    saved = q("SELECT name, formula FROM saved_screens")
    presets |= {f"💾 {n}": f for n, f in zip(saved.name, saved.formula)}
    choice = st.selectbox("Preset or saved screen", list(presets))
    formula = st.text_area("Formula", value=presets[choice] or "ROCE > 20 AND Debt/Equity < 0.5 AND Sales CAGR 3Y > 15 AND Pledge = 0", height=80)
    with st.expander("Available fields"):
        st.write(", ".join(f"`{k}`" for k in sorted(screener.ALIASES)))
        st.caption("Operators: > < >= <= = !=, AND, OR, NOT, parentheses. Raw metric names (e.g. roce_pct) also work.")
    try:
        res = screener.run(formula, W)
    except Exception as e:
        st.error(f"Formula error: {e}")
        return
    st.success(f"{len(res)} stocks match")
    cols = ["name", "industry", "price", "mcap_cr", "pe", "roce_pct", "roe_pct", "rev_cagr_3y_pct", "debt_equity", "pledge_pct",
            "piotroski", "red_flag_count", "score_quality", "score_value", "score_growth", "score_overall"]
    out = res.reindex(columns=cols).sort_values("score_overall", ascending=False).round(2)
    st.dataframe(out, width="stretch", column_config={
        "score_overall": st.column_config.ProgressColumn("Overall", min_value=0, max_value=100, format="%.0f")})
    a, b, c = st.columns(3)
    buf = io.BytesIO()
    out.to_excel(buf)
    a.download_button("⬇ Export to Excel", buf.getvalue(), f"screen_{date.today()}.xlsx")
    name = b.text_input("Save as", placeholder="My screen")
    alert = b.checkbox("Alert when stocks enter / leave", value=True)
    if b.button("💾 Save screen") and name:
        db.upsert("saved_screens", [{"name": name, "formula": formula, "alert": int(alert)}])
        clear()
        st.success("Saved — membership changes will raise alerts after the next run.")
    if choice.startswith("💾 ") and c.button("🗑 Delete this saved screen"):
        n = choice[2:].strip()
        db.execute("DELETE FROM saved_screens WHERE name=?", (n,))
        db.execute("DELETE FROM screen_members WHERE name=?", (n,))
        clear()
        st.rerun()


def watch_page():
    st.title("⭐ Watchlists & Portfolio")
    t1, t2 = st.tabs(["Watchlists", "Portfolio"])
    with t1:
        wl = q("SELECT * FROM watchlists ORDER BY name, symbol")
        names = sorted(set(wl.name) | {"Main"})
        lst = st.selectbox("Watchlist", names)
        with st.form("addw", clear_on_submit=True):
            c = st.columns([3, 2, 4, 1])
            s = c[0].selectbox("Add stock", [""] + sorted(q("SELECT symbol FROM companies").symbol), index=0)
            tgt = c[1].number_input("Price target (optional)", min_value=0.0, value=0.0)
            note = c[2].text_input("Thesis / note")
            new_list = c[3].text_input("New list")
            if st.form_submit_button("Add") and s:
                db.upsert("watchlists", [{"name": new_list or lst, "symbol": s, "note": note, "target_price": tgt or None}])
                db.execute("UPDATE companies SET in_universe=1 WHERE symbol=?", (s,))
                clear()
                st.rerun()
        cur = wl[wl.name == lst].set_index("symbol")
        if len(cur):
            view = cur[["note", "target_price"]].join(W.reindex(columns=["price", "ret_1d", "ret_1m", "pe", "roce_pct", "red_flag_count", "score_overall"]))
            st.dataframe(view.round(2), width="stretch")
            rm = st.multiselect("Remove", list(cur.index))
            if st.button("Remove selected") and rm:
                for s in rm:
                    db.execute("DELETE FROM watchlists WHERE name=? AND symbol=?", (lst, s))
                clear()
                st.rerun()
            missing = [s for s in cur.index if s not in W.index]
            if missing:
                st.info(f"No metrics yet for {', '.join(missing)} — they will be included after the next `daily` / `fundamentals` run.")
    with t2:
        pf = q("SELECT * FROM portfolio")
        with st.form("addp", clear_on_submit=True):
            c = st.columns(4)
            s = c[0].selectbox("Stock", [""] + sorted(q("SELECT symbol FROM companies").symbol))
            qty = c[1].number_input("Quantity", min_value=0.0)
            avg = c[2].number_input("Average buy price", min_value=0.0)
            bd = c[3].date_input("Buy date", value=None)
            if st.form_submit_button("Add / update holding") and s and qty:
                db.upsert("portfolio", [{"symbol": s, "qty": qty, "avg_price": avg, "buy_date": bd.isoformat() if bd else None}])
                db.execute("UPDATE companies SET in_universe=1 WHERE symbol=?", (s,))
                clear()
                st.rerun()
        up = st.file_uploader("Import holdings CSV (columns: symbol, qty, avg_price[, buy_date]) — e.g. exported from your broker", type="csv")
        if up is not None and st.button("Import"):
            d = pd.read_csv(up)
            d.columns = [c.strip().lower() for c in d.columns]
            db.upsert("portfolio", [{"symbol": str(r["symbol"]).upper().replace(".NS", ""), "qty": float(r["qty"]),
                                     "avg_price": float(r["avg_price"]), "buy_date": r.get("buy_date")} for r in d.to_dict("records")])
            clear()
            st.rerun()
        if pf.empty:
            st.info("No holdings yet.")
            return
        pf = pf.set_index("symbol").join(W.reindex(columns=["name", "industry", "price", "score_overall", "red_flag_count"]))
        pf["price"] = pf.price.fillna(pf.avg_price)
        pf["invested"], pf["value"] = pf.qty * pf.avg_price, pf.qty * pf.price
        pf["pnl"], pf["pnl_pct"] = pf.value - pf.invested, (pf.price / pf.avg_price - 1) * 100
        pf["weight_pct"] = pf.value / pf.value.sum() * 100
        c = st.columns(4)
        c[0].metric("Value", fmt(pf.value.sum(), 0))
        c[1].metric("P&L", fmt(pf.pnl.sum(), 0), fmt(pf.pnl.sum() / pf.invested.sum() * 100, 2, "%"))
        c[2].metric("Portfolio score (weighted)", fmt((pf.score_overall * pf.weight_pct).sum() / pf.weight_pct[pf.score_overall.notna()].sum(), 0))
        xirr_v = xirr(pf)
        c[3].metric("XIRR", fmt(xirr_v, 1, "%") if xirr_v is not None else "add buy dates")
        st.dataframe(pf[["name", "qty", "avg_price", "price", "value", "pnl", "pnl_pct", "weight_pct", "score_overall", "red_flag_count"]].round(2),
                     width="stretch")
        a, b = st.columns(2)
        a.plotly_chart(px.pie(pf.reset_index(), values="value", names="symbol", title="Allocation by stock", hole=0.4), width="stretch")
        b.plotly_chart(px.pie(pf.reset_index().fillna({"industry": "Other"}), values="value", names="industry", title="Allocation by sector", hole=0.4),
                       width="stretch")
        rm = st.multiselect("Remove holdings", list(pf.index))
        if st.button("Remove") and rm:
            for s in rm:
                db.execute("DELETE FROM portfolio WHERE symbol=?", (s,))
            clear()
            st.rerun()


def xirr(pf):
    if pf.buy_date.isna().any():
        return None
    flows = [(pd.Timestamp(d), -inv) for d, inv in zip(pf.buy_date, pf.invested)] + [(pd.Timestamp.today(), pf.value.sum())]
    t0 = min(d for d, _ in flows)

    def npv(r):
        return sum(v / (1 + r) ** ((d - t0).days / 365) for d, v in flows)
    lo, hi = -0.99, 10.0
    if npv(lo) * npv(hi) > 0:
        return None
    for _ in range(100):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return mid * 100


def alerts_page():
    st.title("🔔 Alerts centre")
    t1, t2, t3 = st.tabs(["Feed", "Outcome tracking", "Settings & mutes"])
    al = q("SELECT * FROM alerts ORDER BY id DESC LIMIT 3000")
    with t1:
        c = st.columns(4)
        pr = c[0].multiselect("Priority", ["P1", "P2", "P3"], default=["P1", "P2"])
        cats = c[1].multiselect("Category", sorted(al.category.dropna().unique()))
        mine = c[2].checkbox("Only my stocks (watchlist + portfolio)", value=False)
        days = c[3].slider("Days", 1, 90, 7)
        f = al[al.priority.isin(pr) & (al.created_at >= (pd.Timestamp.today() - pd.Timedelta(days=days)).isoformat())]
        if cats:
            f = f[f.category.isin(cats)]
        if mine:
            f = f[f.symbol.isin(tracked())]
        st.caption(f"{len(f)} alerts")
        alert_cards(f, 100)
    with t2:
        st.caption("Price move after each alert — prune rules whose alerts are not useful.")
        o = al.dropna(subset=["ret_1d"])
        if o.empty:
            st.info("Outcomes appear once alerts are at least a day old (updated by the daily job).")
        else:
            st.dataframe(o.groupby("rule")[["ret_1d", "ret_1m", "ret_3m"]].agg(["count", "mean", "median"]).round(2), width="stretch")
    with t3:
        rules = load_rules()
        st.caption(f"Thresholds are stored in {RULES_PATH}")
        edited = {}
        for k, v in rules.items():
            if k.startswith("_"):
                edited[k] = v
                continue
            with st.expander(f"{k}  ·  {v.get('priority')}  ·  {'on' if v.get('enabled') else 'off'}"):
                nv = dict(v)
                nv["enabled"] = st.checkbox("Enabled", v.get("enabled", True), key=f"{k}_en")
                nv["priority"] = st.selectbox("Priority", ["P1", "P2", "P3"], ["P1", "P2", "P3"].index(v.get("priority", "P2")), key=f"{k}_pr")
                for p, val in v.items():
                    if p not in ("enabled", "priority") and isinstance(val, (int, float)):
                        nv[p] = st.number_input(p, value=float(val), key=f"{k}_{p}")
                edited[k] = nv
        if st.button("💾 Save thresholds"):
            RULES_PATH.write_text(json.dumps(edited, indent=2), encoding="utf-8")
            st.success("Saved")
        st.markdown("**Mutes**")
        c = st.columns(3)
        ms = c[0].selectbox("Stock (* = all)", ["*"] + SYMBOLS)
        mr = c[1].selectbox("Rule (* = all)", ["*"] + [k for k in rules if not k.startswith("_")])
        if c[2].button("Mute"):
            db.upsert("mutes", [{"symbol": ms, "rule": mr}])
            clear()
        mutes = q("SELECT * FROM mutes")
        st.dataframe(mutes, hide_index=True)
        if len(mutes) and st.button("Clear all mutes"):
            db.execute("DELETE FROM mutes")
            clear()
            st.rerun()


def compare_page():
    st.title("⚖️ Compare")
    tr = [s for s in tracked() if s in W.index][:3]
    sel = st.multiselect("Pick up to 5 stocks", SYMBOLS, default=tr, max_selections=5, format_func=label)
    if not sel:
        return
    rows = []
    for grp, items in METRIC_GROUPS.items():
        for lab, k, d, s in items:
            if k in W:
                rows.append({"Group": grp, "Metric": lab, **{x: fmt(W.loc[x, k], d, s) for x in sel}})
    for k in ["score_quality", "score_growth", "score_value", "score_momentum", "score_safety", "score_governance", "score_overall"]:
        rows.append({"Group": "Scores", "Metric": k.replace("score_", "").title(), **{x: fmt(W.loc[x].get(k), 0) for x in sel}})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=900)
    pxd = q(f"SELECT symbol, date, close FROM prices_daily WHERE symbol IN ({','.join('?' * len(sel))}) AND date >= date('now','-1 year')", tuple(sel))
    if len(pxd):
        pxd["rebased"] = pxd.groupby("symbol").close.transform(lambda c: c / c.iloc[0] * 100)
        st.plotly_chart(px.line(pxd, x="date", y="rebased", color="symbol", title="1-year performance (rebased to 100)"), width="stretch")


def calendar_page():
    st.title("📅 Calendar")
    only = st.checkbox("Only my stocks", value=False)
    tr = tracked()
    bm = q("SELECT date, symbol, purpose, description FROM board_meetings WHERE date >= date('now','-1 day') ORDER BY date")
    ca = q("SELECT ex_date, record_date, symbol, subject FROM corporate_actions WHERE ex_date >= date('now','-1 day') ORDER BY ex_date")
    if only:
        bm, ca = bm[bm.symbol.isin(tr)], ca[ca.symbol.isin(tr)]
    else:
        bm, ca = bm[bm.symbol.isin(W.index)], ca[ca.symbol.isin(W.index)]
    st.subheader("Board meetings / results dates")
    st.dataframe(bm, hide_index=True, width="stretch")
    st.subheader("Dividends, splits, bonuses, buybacks (ex-dates)")
    st.dataframe(ca, hide_index=True, width="stretch")


GLOSSARY = {
    "P/E": "Price ÷ trailing-12-month earnings per share. Compare with the company's own 5-year median and with peers.",
    "PEG": "P/E ÷ 3-year EPS growth (%). Below 1 = growth looks cheap; above 3 = expensive for its growth.",
    "EV/EBITDA": "(Market cap + debt − cash) ÷ EBITDA. Capital-structure neutral valuation. Not used for banks.",
    "Earnings yield": "EBIT ÷ EV (Greenblatt). Higher = cheaper.",
    "ROE": "Net profit ÷ average shareholders' equity. DuPont splits it into margin × asset turnover × leverage.",
    "ROCE": "EBIT ÷ (total assets − current liabilities). The core quality metric for non-financial businesses; > 15–20% is good.",
    "Debt/Equity": "Total borrowings ÷ equity. < 0.5 is comfortable for most non-financial companies.",
    "Interest coverage": "EBIT ÷ interest expense. < 2x is a warning.",
    "CFO/PAT": "Operating cash flow ÷ net profit. Persistently < 0.7 means profits are not turning into cash.",
    "Accruals ratio": "(PAT − CFO) ÷ total assets. High positive accruals are associated with lower earnings quality.",
    "Debtor days": "Receivables ÷ sales × 365. Rising sharply can mean channel stuffing or weak collections.",
    "Cash conversion cycle": "Debtor days + inventory days − payable days.",
    "Piotroski F-score": "0–9 checklist of improving profitability, leverage, liquidity and efficiency. ≥ 7 is strong, ≤ 3 is weak.",
    "Altman Z (EM)": "Emerging-market Altman score: 3.25 + 6.56·WC/TA + 3.26·RE/TA + 6.72·EBIT/TA + 1.05·Equity/Liabilities. < 4.15 distress, > 5.85 safe.",
    "Beneish M-score": "8-variable model of earnings-manipulation probability. Above −1.78 = elevated risk.",
    "Magic formula": "Greenblatt: rank by earnings yield + return on capital; buy the best combined ranks.",
    "Graham number": "√(22.5 × EPS × book value per share) — Benjamin Graham's maximum fair price for a defensive investor.",
    "Reverse DCF": "The FCF growth rate the current market cap implies (10-year fade, 12% discount, 5% terminal).",
    "Promoter pledge": "% of promoter shares pledged to lenders. > 20%, or rising, is a red flag — falling prices can trigger forced selling.",
    "ASM / GSM": "NSE surveillance frameworks for abnormal price moves / weak fundamentals. Higher margins and trade restrictions apply.",
    "Scores": "Quality, Growth, Value, Momentum, Safety and Governance are 0–100 percentiles versus industry peers. Overall is a weighted blend you can change by profile.",
    "Delivery %": "Share of traded volume actually delivered (not intraday). High delivery on a volume spike suggests real buying/selling.",
}


def learn_page():
    st.title("📚 Learn")
    for k, v in GLOSSARY.items():
        st.markdown(f"**{k}** — {v}")
    st.divider()
    st.markdown("**Data sources (all free):** NSE public APIs & archives (announcements, shareholding, pledges, insider/SAST, bulk/block deals, "
                "corporate actions, board meetings, credit ratings, ASM/GSM, bhavcopy with delivery %, XBRL quarterly results), "
                "Yahoo Finance via yfinance (adjusted prices, ~4-5 years of annual and ~5 quarters of statements), news RSS "
                "(Economic Times, Mint, Business Standard, Business Line, RBI, Google News).")
    st.caption(DISCLAIMER)


def health_page():
    st.title("🩺 Data health")
    meta = q("SELECT key AS source, value AS last_updated FROM meta WHERE key NOT LIKE 'screen:%' ORDER BY key")
    st.dataframe(meta, hide_index=True, width="stretch")
    counts = {t: int(q(f"SELECT COUNT(*) n FROM {t}").n.iloc[0]) for t in
              ["companies", "prices_daily", "financials", "company_info", "shareholding", "pledges", "insider_trades", "deals",
               "announcements", "news", "credit_ratings", "surveillance", "metrics", "alerts"]}
    st.dataframe(pd.DataFrame(counts.items(), columns=["table", "rows"]), hide_index=True)
    cov = W.notna().mean().sort_values()
    st.markdown("**Metric coverage across universe (share of stocks with a value)**")
    st.dataframe(cov.rename("coverage").round(2).to_frame(), width="stretch", height=300)
    st.info("Refresh data from a terminal: `python -m stockalert.cli daily` (or leave `python -m stockalert.cli schedule` running).")
    if st.button("Reload cached data"):
        clear()
        st.rerun()


{PAGES[0]: dashboard, PAGES[1]: stock_page, PAGES[2]: screener_page, PAGES[3]: watch_page, PAGES[4]: alerts_page,
 PAGES[5]: compare_page, PAGES[6]: calendar_page, PAGES[7]: learn_page, PAGES[8]: health_page}[page]()
