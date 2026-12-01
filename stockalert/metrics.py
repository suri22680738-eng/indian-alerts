"""Fundamentals catalog (Section 3), academic models (4.2), red flags (4.3) and composite scores (4.1).

All money values are in Rs. Ratios are plain numbers, *_pct values are in percent."""
import logging
import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

from . import db

log = logging.getLogger("metrics")
FIN_SECTORS = ("financial services",)


# ---------------------------------------------------------------- helpers
def _sd(a, b):
    try:
        if a is None or b is None or b == 0 or pd.isna(a) or pd.isna(b):
            return None
        return float(a) / float(b)
    except (TypeError, ValueError):
        return None


def _pct(a, b):
    r = _sd(a, b)
    return None if r is None else r * 100


def _cagr(first, last, years):
    if first is None or last is None or years <= 0 or pd.isna(first) or pd.isna(last) or first <= 0 or last <= 0:
        return None
    return ((last / first) ** (1 / years) - 1) * 100


def _g(row, k):
    if row is None:
        return None
    v = row.get(k) if isinstance(row, dict) else (row[k] if k in row.index else None)
    return None if v is None or pd.isna(v) else float(v)


def _avg(a, b):
    vals = [v for v in (a, b) if v is not None]
    return sum(vals) / len(vals) if vals else None


def load_financials():
    """Latest version (max as_of) of every value, as a long DataFrame."""
    return db.query("""SELECT f.symbol, f.freq, f.period_end, f.item, f.value FROM financials f
        JOIN (SELECT symbol, freq, period_end, item, MAX(as_of) m FROM financials GROUP BY symbol, freq, period_end, item) l
        ON f.symbol=l.symbol AND f.freq=l.freq AND f.period_end=l.period_end AND f.item=l.item AND f.as_of=l.m""")


def _pivot(df, freq):
    d = df[df.freq == freq]
    if d.empty:
        return pd.DataFrame()
    return d.pivot_table(index="period_end", columns="item", values="value", aggfunc="last").sort_index()


# ---------------------------------------------------------------- per-company
def dcf_value(fcf, growth, shares, net_debt, years=10, discount=0.12, terminal=0.05):
    if not fcf or fcf <= 0 or not shares:
        return None
    pv, cf = 0.0, fcf
    for t in range(1, years + 1):
        g = growth - (growth - terminal) * (t - 1) / (years - 1)  # fade growth to terminal
        cf *= 1 + g
        pv += cf / (1 + discount) ** t
    tv = cf * (1 + terminal) / (discount - terminal) / (1 + discount) ** years
    equity = pv + tv - (net_debt or 0)
    return equity / shares


def reverse_dcf(fcf, mcap, net_debt):
    """Growth rate (%) the current price implies (10y fade, 12% discount)."""
    if not fcf or fcf <= 0 or not mcap:
        return None
    lo, hi = -0.2, 0.6
    for _ in range(60):
        mid = (lo + hi) / 2
        v = dcf_value(fcf, mid, 1, net_debt)
        if v is None:
            return None
        if v > mcap:
            hi = mid
        else:
            lo = mid
    return round(mid * 100, 2)


def piotroski(cur, prev):
    if cur is None or prev is None:
        return None
    pts, n = 0, 0

    def t(cond):
        nonlocal pts, n
        if cond is None:
            return
        n += 1
        pts += int(bool(cond))

    ta, ta0 = _g(cur, "total_assets"), _g(prev, "total_assets")
    ni, ni0 = _g(cur, "net_income"), _g(prev, "net_income")
    cfo = _g(cur, "cfo")
    roa, roa0 = _sd(ni, ta), _sd(ni0, ta0)
    t(None if roa is None else roa > 0)
    t(None if cfo is None else cfo > 0)
    t(None if roa is None or roa0 is None else roa > roa0)
    t(None if cfo is None or ni is None else cfo > ni)
    lev, lev0 = _sd(_g(cur, "total_debt") or 0, ta), _sd(_g(prev, "total_debt") or 0, ta0)
    t(None if lev is None or lev0 is None else lev <= lev0)
    cr, cr0 = _sd(_g(cur, "current_assets"), _g(cur, "current_liabilities")), _sd(_g(prev, "current_assets"), _g(prev, "current_liabilities"))
    t(None if cr is None or cr0 is None else cr > cr0)
    sh, sh0 = _g(cur, "shares"), _g(prev, "shares")
    t(None if sh is None or sh0 is None else sh <= sh0 * 1.005)
    gm = _sd(_g(cur, "gross_profit") or _g(cur, "ebitda"), _g(cur, "revenue"))
    gm0 = _sd(_g(prev, "gross_profit") or _g(prev, "ebitda"), _g(prev, "revenue"))
    t(None if gm is None or gm0 is None else gm > gm0)
    at, at0 = _sd(_g(cur, "revenue"), ta), _sd(_g(prev, "revenue"), ta0)
    t(None if at is None or at0 is None else at > at0)
    if n < 6:
        return None
    return round(pts * 9 / n)  # scale to 0-9 when a test is missing


def beneish(cur, prev):
    """8-variable Beneish M-score. Missing indices default to 1 (neutral). > -1.78 = possible manipulation."""
    if cur is None or prev is None:
        return None
    s, s0 = _g(cur, "revenue"), _g(prev, "revenue")
    ta, ta0 = _g(cur, "total_assets"), _g(prev, "total_assets")
    if not s or not s0 or not ta or not ta0:
        return None

    def idx(v, default=1.0):
        return default if v is None or not math.isfinite(v) else v

    dsri = idx(_sd(_sd(_g(cur, "receivables"), s), _sd(_g(prev, "receivables"), s0)))
    gm = _sd(_g(cur, "gross_profit"), s)
    gm0 = _sd(_g(prev, "gross_profit"), s0)
    gmi = idx(_sd(gm0, gm))
    aq = lambda r, t: None if _g(r, "current_assets") is None or _g(r, "ppe") is None else 1 - (_g(r, "current_assets") + _g(r, "ppe")) / t  # noqa
    aqi = idx(_sd(aq(cur, ta), aq(prev, ta0)))
    sgi = s / s0
    dr = lambda r: None if _g(r, "depreciation") is None or _g(r, "ppe") is None else _g(r, "depreciation") / (_g(r, "depreciation") + _g(r, "ppe"))  # noqa
    depi = idx(_sd(dr(prev), dr(cur)))
    sgai = idx(_sd(_sd(_g(cur, "sga"), s), _sd(_g(prev, "sga"), s0)))
    lvgi = idx(_sd(_sd(_g(cur, "total_liabilities"), ta), _sd(_g(prev, "total_liabilities"), ta0)))
    ni, cfo = _g(cur, "net_income"), _g(cur, "cfo")
    tata = 0.0 if ni is None or cfo is None else (ni - cfo) / ta
    m = (-4.84 + 0.92 * dsri + 0.528 * gmi + 0.404 * aqi + 0.892 * sgi + 0.115 * depi - 0.172 * sgai
         + 4.679 * tata - 0.327 * lvgi)
    return round(m, 3)


def company_metrics(sym, fin, px, nifty, info, is_fin):
    m = {}
    A = _pivot(fin, "A")
    Q = _pivot(fin, "Q")
    QN = _pivot(fin, "QN")
    for P in (A, Q):  # Yahoo often lacks EPS for Indian stocks -> derive it
        if len(P) and "net_income" in P and "shares" in P:
            derived = P["net_income"] / P["shares"]
            P["eps"] = P["eps"].fillna(derived) if "eps" in P else derived
    cur = A.iloc[-1] if len(A) else None
    prev = A.iloc[-2] if len(A) > 1 else None

    # ---- price & market context
    price = None
    if px is not None and len(px):
        c = px["close"].astype(float)
        price = float(c.iloc[-1])
        m["price"] = price
        def ret(n):
            return (c.iloc[-1] / c.iloc[-n - 1] - 1) * 100 if len(c) > n else None
        m["ret_1d"], m["ret_1w"] = ret(1), ret(5)
        m["ret_1m"], m["ret_3m"], m["ret_6m"], m["ret_12m"] = ret(21), ret(63), ret(126), ret(252)
        if nifty is not None and len(nifty) > 252 and m["ret_12m"] is not None:
            m["rs_12m"] = m["ret_12m"] - (nifty.iloc[-1] / nifty.iloc[-253] - 1) * 100
        if nifty is not None and len(nifty) > 126 and m["ret_6m"] is not None:
            m["rs_6m"] = m["ret_6m"] - (nifty.iloc[-1] / nifty.iloc[-127] - 1) * 100
        dma50, dma200 = c.tail(50).mean(), c.tail(200).mean()
        m["dma50"], m["dma200"] = dma50, dma200 if len(c) >= 200 else None
        m["above_50dma"] = float(price > dma50)
        if len(c) >= 201:
            m["above_200dma"] = float(price > dma200)
            prev200 = c.iloc[-201:-1].mean()
            m["dma200_cross"] = 1.0 if (c.iloc[-2] <= prev200 and price > dma200) else (-1.0 if (c.iloc[-2] >= prev200 and price < dma200) else 0.0)
        last252 = px.tail(252)
        hi, lo = last252["high"].fillna(last252["close"]).max(), last252["low"].fillna(last252["close"]).min()
        m["high_52w"], m["low_52w"] = hi, lo
        m["dist_52wh_pct"] = (price / hi - 1) * 100 if hi else None
        m["dist_52wl_pct"] = (price / lo - 1) * 100 if lo else None
        m["new_52w_high"] = float(price >= hi * 0.999) if hi else None
        m["new_52w_low"] = float(price <= lo * 1.001) if lo else None
        r = c.pct_change().dropna().tail(252)
        m["volatility_pct"] = r.std() * np.sqrt(252) * 100 if len(r) > 20 else None
        if nifty is not None and len(r) > 60:
            nr = nifty.pct_change().reindex(r.index).dropna()
            jr = r.reindex(nr.index)
            if len(nr) > 60 and nr.var() > 0:
                m["beta"] = float(np.cov(jr, nr)[0, 1] / nr.var())
        v = px["volume"].astype(float)
        m["adtv_cr"] = float((c.tail(20) * v.tail(20)).mean() / 1e7)
        if len(v) > 21:
            m["vol_multiple"] = float(v.iloc[-1] / v.iloc[-21:-1].mean()) if v.iloc[-21:-1].mean() else None
        if "deliv_pct" in px:
            dp = px["deliv_pct"].dropna()
            m["deliv_pct"] = float(dp.iloc[-1]) if len(dp) else None
            m["deliv_pct_20d"] = float(dp.tail(20).mean()) if len(dp) else None

    shares = (info or {}).get("shares_out") or _g(cur, "shares")
    mcap = (price * shares) if (price and shares) else (info or {}).get("market_cap")
    m["mcap_cr"] = mcap / 1e7 if mcap else None
    m["shares"] = shares

    # ---- TTM from quarterly (prefer NSE XBRL)
    def ttm(item):
        for P in (Q, QN):  # Yahoo quarterly is usually consolidated; NSE XBRL often standalone
            if item in P and P[item].tail(4).notna().sum() == 4:
                return float(P[item].tail(4).sum())
        return _g(cur, item)

    ttm_rev, ttm_ni = ttm("revenue"), ttm("net_income")
    ttm_ebitda = ttm("ebitda")
    if ttm_ebitda is None and ttm("pbt") is not None:
        ttm_ebitda = ttm("pbt") + (ttm("interest_expense") or 0) + (ttm("depreciation") or 0)
    m["ttm_revenue_cr"] = ttm_rev / 1e7 if ttm_rev else None
    m["ttm_profit_cr"] = ttm_ni / 1e7 if ttm_ni else None

    # ---- valuation
    eq = _g(cur, "equity")
    debt, cash = _g(cur, "total_debt") or 0, _g(cur, "cash") or 0
    ev = mcap + (0 if is_fin else debt - cash) if mcap else None
    ebit = _g(cur, "ebit")
    if mcap:
        m["pe"] = mcap / ttm_ni if ttm_ni and ttm_ni > 0 else None
        m["pb"] = mcap / eq if eq and eq > 0 else None
        m["ps"] = mcap / ttm_rev if ttm_rev else None
        if not is_fin:
            m["ev_ebitda"] = ev / ttm_ebitda if ttm_ebitda and ttm_ebitda > 0 else None
            m["ev_sales"] = ev / ttm_rev if ttm_rev else None
            m["earnings_yield_pct"] = _pct(ebit, ev) if ev and ev > 0 else None
        fcf = _g(cur, "fcf") or ((_g(cur, "cfo") or 0) + (_g(cur, "capex") or 0) if _g(cur, "cfo") is not None else None)
        m["fcf_yield_pct"] = _pct(fcf, mcap) if fcf is not None else None
        div = _g(cur, "dividends_paid")
        m["dividend_yield_pct"] = abs(div) / mcap * 100 if div else 0.0
    # EPS-based
    eps_ttm = (ttm_ni / shares) if (ttm_ni and shares) else None
    m["eps_ttm"] = eps_ttm
    bvps = eq / shares if (eq and shares) else None
    m["bvps"] = bvps
    if eps_ttm and bvps and eps_ttm > 0 and bvps > 0:
        m["graham_number"] = math.sqrt(22.5 * eps_ttm * bvps)
        if price:
            m["graham_upside_pct"] = (m["graham_number"] / price - 1) * 100

    # ---- profitability (annual)
    if cur is not None:
        ni = _g(cur, "net_income")
        rev = _g(cur, "revenue")
        ta = _g(cur, "total_assets")
        eq0 = _g(prev, "equity") if prev is not None else None
        ta0 = _g(prev, "total_assets") if prev is not None else None
        m["roe_pct"] = _pct(ni, _avg(eq, eq0))
        m["roa_pct"] = _pct(ni, _avg(ta, ta0))
        cl = _g(cur, "current_liabilities")
        if not is_fin:
            ce = (ta - cl) if (ta and cl is not None) else None
            m["roce_pct"] = _pct(ebit, ce)
            tax_rate = _sd(_g(cur, "tax"), _g(cur, "pbt"))
            tax_rate = min(max(tax_rate, 0), 0.4) if tax_rate is not None else 0.25
            m["roic_pct"] = _pct(ebit * (1 - tax_rate) if ebit else None, _g(cur, "invested_capital"))
        else:
            m["roce_pct"] = None
        m["gross_margin_pct"] = _pct(_g(cur, "gross_profit"), rev)
        m["ebitda_margin_pct"] = _pct(_g(cur, "ebitda"), rev)
        m["op_margin_pct"] = _pct(_g(cur, "operating_income"), rev)
        m["net_margin_pct"] = _pct(ni, rev)
        if "operating_income" in A and "revenue" in A:
            om = (A["operating_income"] / A["revenue"] * 100).dropna()
            m["op_margin_std"] = float(om.std()) if len(om) >= 3 else None
        # DuPont
        m["dupont_margin_pct"] = m["net_margin_pct"]
        m["dupont_turnover"] = _sd(rev, ta)
        m["dupont_leverage"] = _sd(ta, eq)

        # ---- growth
        n = len(A)
        if "revenue" in A:
            r = A["revenue"]
            m["rev_growth_yoy_pct"] = _pct(r.iloc[-1] - r.iloc[-2], r.iloc[-2]) if n > 1 else None
            k = min(3, n - 1)
            m["rev_cagr_3y_pct"] = _cagr(r.iloc[-1 - k], r.iloc[-1], k) if k >= 2 else None
            yoy = r.pct_change().dropna()
            m["growth_consistency"] = float((yoy > 0).sum()) if len(yoy) else None
            m["growth_years"] = float(len(yoy))
        if "net_income" in A:
            p = A["net_income"]
            k = min(3, n - 1)
            m["profit_growth_yoy_pct"] = _pct(p.iloc[-1] - p.iloc[-2], abs(p.iloc[-2])) if n > 1 else None
            m["profit_cagr_3y_pct"] = _cagr(p.iloc[-1 - k], p.iloc[-1], k) if k >= 2 else None
        if "eps" in A:
            e = A["eps"].dropna()
            k = min(3, len(e) - 1)
            m["eps_cagr_3y_pct"] = _cagr(e.iloc[-1 - k], e.iloc[-1], k) if k >= 2 else None
        if "ebitda" in A:
            e = A["ebitda"].dropna()
            k = min(3, len(e) - 1)
            m["ebitda_cagr_3y_pct"] = _cagr(e.iloc[-1 - k], e.iloc[-1], k) if k >= 2 else None
        if "equity" in A:
            e = A["equity"].dropna()
            k = len(e) - 1
            m["bv_cagr_pct"] = _cagr(e.iloc[0], e.iloc[-1], k) if k >= 2 else None
        if m.get("pe") and m.get("eps_cagr_3y_pct") and m["eps_cagr_3y_pct"] > 0:
            m["peg"] = m["pe"] / m["eps_cagr_3y_pct"]

        # ---- financial health
        if not is_fin:
            m["debt_equity"] = _sd(debt, eq) if eq and eq > 0 else None
            m["net_debt_ebitda"] = _sd(debt - cash, ttm_ebitda) if ttm_ebitda and ttm_ebitda > 0 else None
            intr = _g(cur, "interest_expense")
            m["interest_coverage"] = (ebit / intr) if (ebit is not None and intr and intr > 0) else (100.0 if ebit and ebit > 0 else None)
            m["current_ratio"] = _sd(_g(cur, "current_assets"), cl)
            inv = _g(cur, "inventory") or 0
            m["quick_ratio"] = _sd((_g(cur, "current_assets") or 0) - inv, cl) if cl else None
            tl = _g(cur, "total_liabilities")
            ca = _g(cur, "current_assets")
            if ta and tl and ca is not None and cl is not None:
                re_ = _g(cur, "retained_earnings") or 0
                m["altman_z_em"] = 3.25 + 6.56 * (ca - cl) / ta + 3.26 * re_ / ta + 6.72 * (ebit or 0) / ta + 1.05 * (eq or 0) / tl
            if prev is not None:
                eq0p = _g(prev, "equity")
                m["debt_equity_prev"] = _sd(_g(prev, "total_debt") or 0, eq0p) if eq0p and eq0p > 0 else None

        # ---- cash flow quality
        cfo = _g(cur, "cfo")
        m["cfo_cr"] = cfo / 1e7 if cfo is not None else None
        m["cfo_pat"] = _sd(cfo, ni) if ni and ni > 0 else None
        m["cfo_ebitda"] = _sd(cfo, _g(cur, "ebitda")) if _g(cur, "ebitda") and _g(cur, "ebitda") > 0 else None
        fcf = _g(cur, "fcf")
        m["fcf_cr"] = fcf / 1e7 if fcf is not None else None
        capex = _g(cur, "capex")
        m["capex_intensity_pct"] = _pct(abs(capex), rev) if capex is not None else None
        m["accruals_ratio"] = _sd((ni or 0) - (cfo or 0), ta) if cfo is not None else None
        if "cfo" in A and "net_income" in A and n >= 2:
            ratios = (A["cfo"] / A["net_income"]).tail(2)
            m["cfo_pat_2y_max"] = float(ratios.max()) if ratios.notna().all() and (A["net_income"].tail(2) > 0).all() else None
        if "cfo" in A and "net_income" in A and n >= 3:
            p3, c3 = A["net_income"].tail(3).values, A["cfo"].tail(3).values
            m["pat_up_cfo_down_2y"] = float(p3[2] > p3[1] > p3[0] and c3[2] < c3[1] < c3[0])
        if "cfo" in A and "net_income" in A and n >= 2:
            m["pat_up_cfo_down_1y"] = float(A["net_income"].iloc[-1] > A["net_income"].iloc[-2] and A["cfo"].iloc[-1] < A["cfo"].iloc[-2])

        # ---- efficiency / working capital
        if not is_fin:
            cogs = _g(cur, "cogs")
            def days(row, item, base):
                return _sd(_g(row, item), _g(row, base)) * 365 if _sd(_g(row, item), _g(row, base)) is not None else None
            m["debtor_days"] = days(cur, "receivables", "revenue")
            m["inventory_days"] = days(cur, "inventory", "cogs") if cogs else None
            m["payable_days"] = days(cur, "payables", "cogs") if cogs else None
            if None not in (m["debtor_days"], m["inventory_days"], m["payable_days"]):
                m["cash_conversion_cycle"] = m["debtor_days"] + m["inventory_days"] - m["payable_days"]
            m["asset_turnover"] = _sd(rev, ta)
            m["wc_to_sales_pct"] = _pct(_g(cur, "working_capital"), rev)
            if prev is not None:
                dd0 = days(prev, "receivables", "revenue")
                id0 = days(prev, "inventory", "cogs") if _g(prev, "cogs") else None
                m["debtor_days_chg_pct"] = _pct(m["debtor_days"] - dd0, dd0) if (m["debtor_days"] is not None and dd0) else None
                m["inventory_days_chg_pct"] = _pct(m["inventory_days"] - id0, id0) if (m["inventory_days"] is not None and id0) else None

        # ---- dilution
        if "shares" in A:
            s = A["shares"].dropna()
            if len(s) >= 2:
                m["dilution_pct"] = _pct(s.iloc[-1] - s.iloc[0], s.iloc[0])

        # ---- academic models
        m["piotroski"] = piotroski(cur, prev)
        if not is_fin:
            m["beneish_m"] = beneish(cur, prev)
        # Graham defensive criteria (adapted to India; count out of 7)
        if "net_income" in A:
            crit = [
                (m.get("mcap_cr") or 0) > 2000,
                (m.get("current_ratio") or 0) > 2 if not is_fin else True,
                bool((A["net_income"].dropna() > 0).all()),
                (_g(cur, "dividends_paid") or 0) != 0,
                (m.get("eps_cagr_3y_pct") or 0) > 3,
                0 < (m.get("pe") or 999) < 15,
                0 < (m.get("pe") or 999) * (m.get("pb") or 999) < 22.5,
            ]
            m["graham_criteria"] = float(sum(crit))

    if is_fin and len(QN):
        last = QN.iloc[-1]
        for k in ("gross_npa_pct", "net_npa_pct", "car_pct"):
            if k in QN and pd.notna(last.get(k)):
                m[k] = float(last[k])

    # ---- quarterly results (prefer NSE XBRL)
    P = QN if ("revenue" in QN and len(QN) >= 2) else Q
    if len(P) and "revenue" in P:
        P = P.copy()
        P.index = pd.to_datetime(P.index)
        lastq = P.index[-1]
        m["last_quarter"] = float(lastq.strftime("%Y%m%d"))
        yago = P[(P.index <= lastq - pd.Timedelta(days=350)) & (P.index >= lastq - pd.Timedelta(days=380))]
        prevq = P.iloc[-2] if len(P) > 1 else None
        lq = P.iloc[-1]
        if len(yago):
            yq = yago.iloc[-1]
            m["rev_yoy_q_pct"] = _pct(_g(lq, "revenue") - _g(yq, "revenue"), _g(yq, "revenue")) if _g(lq, "revenue") and _g(yq, "revenue") else None
            if _g(lq, "net_income") is not None and _g(yq, "net_income"):
                m["pat_yoy_q_pct"] = _pct(_g(lq, "net_income") - _g(yq, "net_income"), abs(_g(yq, "net_income")))
            om = lambda r: _pct((_g(r, "pbt") or 0) + (_g(r, "interest_expense") or 0) + (_g(r, "depreciation") or 0) - (_g(r, "other_income") or 0), _g(r, "revenue")) if _g(r, "pbt") is not None else _pct(_g(r, "operating_income"), _g(r, "revenue"))  # noqa
            a, b = om(lq), om(yq)
            if a is not None and b is not None:
                m["op_margin_q_pct"], m["op_margin_q_yoy_bps"] = a, (a - b) * 100
        if prevq is not None:
            m["rev_qoq_pct"] = _pct(_g(lq, "revenue") - _g(prevq, "revenue"), _g(prevq, "revenue")) if _g(lq, "revenue") and _g(prevq, "revenue") else None
            if _g(lq, "net_income") is not None and _g(prevq, "net_income"):
                m["pat_qoq_pct"] = _pct(_g(lq, "net_income") - _g(prevq, "net_income"), abs(_g(prevq, "net_income")))
        if m.get("rev_yoy_q_pct") is not None and m.get("rev_cagr_3y_pct") is not None:
            m["growth_acceleration"] = m["rev_yoy_q_pct"] - m["rev_cagr_3y_pct"]

    # ---- historical valuation band: monthly price / trailing annual EPS known at that time
    if px is not None and len(px) > 300 and "eps" in A and price:
        eps = A["eps"].dropna()
        eps.index = pd.to_datetime(eps.index) + pd.Timedelta(days=60)  # point-in-time: results ~60 days after FY end
        monthly = px.set_index(pd.to_datetime(px["date"]))["close"].resample("ME").last().dropna()
        pes = []
        for d, p in monthly.items():
            known = eps[eps.index <= d]
            if len(known) and known.iloc[-1] > 0:
                pes.append(p / known.iloc[-1])
        if len(pes) >= 24 and m.get("pe"):
            pes = np.array(pes)
            m["pe_5y_median"] = float(np.median(pes))
            m["pe_5y_p90"] = float(np.percentile(pes, 90))
            m["pe_vs_median_pct"] = (m["pe"] / m["pe_5y_median"] - 1) * 100
            m["pe_percentile_hist"] = float((pes < m["pe"]).mean() * 100)

    # ---- intrinsic value
    if cur is not None and shares and mcap and not is_fin:  # FCF-DCF is meaningless for lenders
        fcfs =(A["fcf"].tail(3).dropna() if "fcf" in A else pd.Series(dtype=float))
        base = float(fcfs.mean()) if len(fcfs) else None
        g = min(max((m.get("rev_cagr_3y_pct") or 8) / 100, 0.0), 0.18)
        nd = 0 if is_fin else (debt - cash)
        iv = dcf_value(base, g, shares, nd)
        if iv and price:
            m["dcf_value"] = iv
            m["dcf_upside_pct"] = (iv / price - 1) * 100
        m["implied_growth_pct"] = reverse_dcf(base, mcap, nd)
    return {k: (float(v) if v is not None and not (isinstance(v, float) and not math.isfinite(v)) else None)
            for k, v in m.items()}


# ---------------------------------------------------------------- ownership / events (cross-table)
def ownership_metrics():
    out = {}
    sh = db.query("SELECT symbol, date, promoter_pct FROM shareholding WHERE promoter_pct IS NOT NULL")
    sh["d"] = pd.to_datetime(sh.date, errors="coerce")
    for s, g in sh.sort_values("d").groupby("symbol"):
        g = g.drop_duplicates("d")
        o = out.setdefault(s, {})
        o["promoter_pct"] = g.promoter_pct.iloc[-1]
        if len(g) > 1:
            o["promoter_chg_qoq"] = g.promoter_pct.iloc[-1] - g.promoter_pct.iloc[-2]
        if len(g) > 4:
            o["promoter_chg_1y"] = g.promoter_pct.iloc[-1] - g.promoter_pct.iloc[-5]
    pl = db.query("SELECT symbol, shp_date, broadcast, pledged_of_promoter FROM pledges")
    pl["d"] = pd.to_datetime(pl.broadcast, errors="coerce")
    for s, g in pl.sort_values("d").groupby("symbol"):
        o = out.setdefault(s, {})
        o["pledge_pct"] = g.pledged_of_promoter.iloc[-1]
        if len(g) > 1:
            o["pledge_chg"] = g.pledged_of_promoter.iloc[-1] - g.pledged_of_promoter.iloc[-2]
    it = db.query("SELECT symbol, side, value, trade_date FROM insider_trades WHERE trade_date >= date('now','-365 days')")
    it["d"] = pd.to_datetime(it.trade_date, errors="coerce")
    it["signed"] = np.where(it.side == "BUY", it.value.fillna(0), np.where(it.side == "SELL", -it.value.fillna(0), 0))
    now = pd.Timestamp.today()
    for s, g in it.groupby("symbol"):
        o = out.setdefault(s, {})
        for label, days in (("3m", 90), ("6m", 180), ("12m", 365)):
            o[f"insider_net_{label}_cr"] = g[g.d >= now - pd.Timedelta(days=days)].signed.sum() / 1e7
    ev = db.query("""SELECT symbol, event_type, category, text FROM announcements WHERE dt >= date('now','-365 days')
                     AND event_type IN ('governance_exit','regulatory','dilution')""")
    for s, g in ev.groupby("symbol"):
        o = out.setdefault(s, {})
        o["gov_exits_1y"] = float((g.event_type == "governance_exit").sum())
        o["regulatory_events_1y"] = float((g.event_type == "regulatory").sum())
        o["dilution_events_1y"] = float((g.event_type == "dilution").sum())
        o["auditor_exit_1y"] = float(g[g.event_type == "governance_exit"].text.str.contains("auditor", case=False, na=False).any())
    cr = db.query("""SELECT symbol, action, outlook FROM credit_ratings WHERE date >= date('now','-365 days') AND symbol IS NOT NULL""")
    for s, g in cr.groupby("symbol"):
        o = out.setdefault(s, {})
        o["rating_downgrades_1y"] = float(g.action.str.contains("downgrade", case=False, na=False).sum()
                                          + g.outlook.str.contains("negative", case=False, na=False).sum())
    sv = db.query("SELECT symbol, kind FROM surveillance WHERE last_seen >= date('now','-3 days')")
    for s in sv.symbol.unique():
        out.setdefault(s, {})["in_surveillance"] = 1.0
    # news / announcement sentiment: materiality-weighted, 30 & 90 days
    nw = db.query("""SELECT symbol, published d, sentiment, materiality FROM news WHERE symbol IS NOT NULL AND published >= date('now','-90 days')
                     UNION ALL SELECT symbol, dt d, sentiment, materiality FROM announcements WHERE dt >= date('now','-90 days') AND event_type!='other'""")
    nw["d"] = pd.to_datetime(nw.d, errors="coerce")
    for s, g in nw.groupby("symbol"):
        o = out.setdefault(s, {})
        for label, days in (("30d", 30), ("90d", 90)):
            w = g[g.d >= now - pd.Timedelta(days=days)]
            if len(w) and w.materiality.sum() > 0:
                o[f"sentiment_{label}"] = float((w.sentiment * w.materiality).sum() / w.materiality.sum())
                o[f"news_count_{label}"] = float(len(w))
    return out


# ---------------------------------------------------------------- red flags (4.3)
def red_flags(m):
    f = []
    g = lambda k: m.get(k)  # noqa
    if g("pat_up_cfo_down_2y") == 1:
        f.append("Profit growing but operating cash flow falling for 2+ years")
    if (g("debtor_days_chg_pct") or 0) > 25:
        f.append(f"Debtor days up {g('debtor_days_chg_pct'):.0f}% YoY")
    if (g("inventory_days_chg_pct") or 0) > 25:
        f.append(f"Inventory days up {g('inventory_days_chg_pct'):.0f}% YoY")
    if (g("pledge_pct") or 0) > 20:
        f.append(f"Promoter pledge {g('pledge_pct'):.1f}% (> 20%)")
    elif (g("pledge_chg") or 0) > 0.5:
        f.append(f"Promoter pledge rising (+{g('pledge_chg'):.1f} pts)")
    if g("auditor_exit_1y") == 1:
        f.append("Auditor resignation in the last 12 months")
    if (g("dilution_pct") or 0) > 10 or (g("dilution_events_1y") or 0) >= 2:
        f.append("Frequent / large equity dilution")
    if (g("rating_downgrades_1y") or 0) > 0:
        f.append("Credit rating downgrade or negative outlook in last 12 months")
    if g("in_surveillance") == 1:
        f.append("Stock under ASM/GSM surveillance")
    if (g("regulatory_events_1y") or 0) > 0:
        f.append("Regulatory action / SEBI order / forensic audit / search reported")
    if g("beneish_m") is not None and g("beneish_m") > -1.78:
        f.append(f"Beneish M-score {g('beneish_m'):.2f} (> -1.78: earnings-manipulation risk)")
    if g("altman_z_em") is not None and g("altman_z_em") < 4.15:
        f.append(f"Altman Z (EM) {g('altman_z_em'):.2f} - distress zone")
    if g("cfo_pat_2y_max") is not None and g("cfo_pat_2y_max") < 0.7:
        f.append("Cash conversion (CFO/PAT) below 70% for 2 years")
    return f


# ---------------------------------------------------------------- scores (4.1)
SCORE_DEF = {  # metric: +1 higher is better, -1 lower is better
    "quality": {"roe_pct": 1, "roce_pct": 1, "op_margin_std": -1, "cfo_pat": 1, "debt_equity": -1, "piotroski": 1, "roa_pct": 1},
    "growth": {"rev_cagr_3y_pct": 1, "eps_cagr_3y_pct": 1, "profit_cagr_3y_pct": 1, "growth_consistency": 1,
               "rev_yoy_q_pct": 1, "pat_yoy_q_pct": 1, "growth_acceleration": 1},
    "value": {"pe": -1, "ev_ebitda": -1, "pb": -1, "fcf_yield_pct": 1, "pe_vs_median_pct": -1, "earnings_yield_pct": 1},
    "momentum": {"ret_6m": 1, "ret_12m": 1, "rs_12m": 1, "rs_6m": 1, "dist_52wh_pct": 1, "pat_yoy_q_pct": 1},
    "safety": {"altman_z_em": 1, "interest_coverage": 1, "net_debt_ebitda": -1, "current_ratio": 1, "pledge_pct": -1, "volatility_pct": -1},
    "governance": {"pledge_pct": -1, "dilution_pct": -1, "gov_exits_1y": -1, "regulatory_events_1y": -1,
                   "rating_downgrades_1y": -1, "in_surveillance": -1, "promoter_pct": 1},
}
PROFILES = {
    "Balanced": {"quality": 0.25, "growth": 0.2, "value": 0.2, "momentum": 0.1, "safety": 0.15, "governance": 0.1, "sentiment": 0.0},
    "Quality investor": {"quality": 0.4, "growth": 0.2, "value": 0.1, "momentum": 0.05, "safety": 0.15, "governance": 0.1, "sentiment": 0.0},
    "Value investor": {"quality": 0.2, "growth": 0.1, "value": 0.4, "momentum": 0.05, "safety": 0.15, "governance": 0.1, "sentiment": 0.0},
    "Growth investor": {"quality": 0.2, "growth": 0.4, "value": 0.1, "momentum": 0.15, "safety": 0.1, "governance": 0.05, "sentiment": 0.0},
    "Momentum trader": {"quality": 0.1, "growth": 0.2, "value": 0.05, "momentum": 0.45, "safety": 0.1, "governance": 0.05, "sentiment": 0.05},
}
NEUTRAL_ZERO = {"gov_exits_1y", "regulatory_events_1y", "rating_downgrades_1y", "in_surveillance", "dilution_events_1y"}


def compute_scores(wide, groups):
    """Sector-relative percentile scores 0-100. Peer group = industry if >= 8 members, else whole universe."""
    w = wide.copy()
    for k in NEUTRAL_ZERO:
        if k in w:
            w[k] = w[k].fillna(0)
        else:
            w[k] = 0.0
    if "pe" in w:
        w.loc[w["pe"] <= 0, "pe"] = np.nan
    grp = groups.reindex(w.index).fillna("Other")
    big = grp.map(grp.value_counts()) >= 8
    grp = grp.where(big, "ALL")
    scores = pd.DataFrame(index=w.index)
    for name, comp in SCORE_DEF.items():
        parts = []
        for metric, sign in comp.items():
            if metric not in w:
                continue
            col = w[metric] * sign
            pr = col.groupby(grp).rank(pct=True)
            all_pr = col.rank(pct=True)
            pr = pr.where(grp != "ALL", all_pr)
            parts.append(pr)
        if parts:
            df = pd.concat(parts, axis=1)
            cnt = df.notna().sum(axis=1)
            scores[name] = (df.mean(axis=1) * 100).where(cnt >= max(2, len(parts) // 2))
    sent = w.get("sentiment_90d")
    scores["sentiment"] = (50 + 50 * sent).clip(0, 100) if sent is not None else np.nan
    for prof, weights in PROFILES.items():
        scores["overall_" + prof.split()[0].lower()] = blend(scores, weights)
    scores["overall"] = scores["overall_balanced"]
    return scores.round(1)


def blend(scores, weights):
    num = sum(scores[k].fillna(50) * v for k, v in weights.items() if k in scores and v)
    den = sum(v for k, v in weights.items() if k in scores and v)
    return num / den if den else np.nan


# ---------------------------------------------------------------- orchestrator
def compute_all():
    syms = db.universe()
    comp = db.query("SELECT symbol, industry, sector FROM companies WHERE in_universe=1").set_index("symbol")
    info = db.query("SELECT * FROM company_info").set_index("symbol")
    fin = load_financials()
    fin_by = dict(tuple(fin.groupby("symbol")))
    since = (date.today() - timedelta(days=5 * 366)).isoformat()
    px = db.query("SELECT symbol, date, open, high, low, close, volume, deliv_pct FROM prices_daily WHERE date >= ? AND close IS NOT NULL ORDER BY date", (since,))
    px_by = dict(tuple(px.groupby("symbol")))
    nifty = px_by.get("^NIFTY50")
    nifty_s = nifty.set_index("date")["close"].astype(float) if nifty is not None else None
    own = ownership_metrics()
    rows = {}
    for s in syms:
        inf = info.loc[s].to_dict() if s in info.index else {}
        ind = str(comp.loc[s, "industry"] if s in comp.index else "") or str(inf.get("yf_sector") or "")
        is_fin = ind.lower() in FIN_SECTORS or str(inf.get("yf_sector") or "").lower() in FIN_SECTORS
        p = px_by.get(s)
        if p is not None:
            p = p.reset_index(drop=True)
            p.index = p["date"].values
        try:
            m = company_metrics(s, fin_by.get(s, fin.iloc[0:0]), p, nifty_s, inf, is_fin)
        except Exception as e:
            log.warning("metrics %s: %s", s, e)
            m = {}
        m.update({k: (float(v) if v is not None else None) for k, v in own.get(s, {}).items()})
        m["is_financial"] = float(is_fin)
        m["red_flag_count"] = float(len(red_flags(m)))
        rows[s] = m
    wide = pd.DataFrame.from_dict(rows, orient="index")
    # size buckets (SEBI: top 100 large, 101-250 mid, rest small; < Rs 500 Cr micro)
    if "mcap_cr" in wide:
        rk = wide["mcap_cr"].rank(ascending=False)
        wide["size_bucket"] = np.select([rk <= 100, rk <= 250, wide["mcap_cr"] < 500], [1, 2, 4], 3)
    # Magic formula rank
    if "earnings_yield_pct" in wide and "roce_pct" in wide:
        ok = wide["earnings_yield_pct"].notna() & wide["roce_pct"].notna() & (wide.get("is_financial", 0) == 0)
        r = wide.loc[ok, "earnings_yield_pct"].rank(ascending=False) + wide.loc[ok, "roce_pct"].rank(ascending=False)
        wide.loc[ok, "magic_formula_rank"] = r.rank()
    groups = comp["industry"].fillna(info["yf_sector"] if "yf_sector" in info else None)
    scores = compute_scores(wide, groups)
    for c in scores:
        wide["score_" + c] = scores[c]
    save_metrics(wide)
    log.info("metrics: %d companies, %d metrics", len(wide), wide.shape[1])
    return wide


def save_metrics(wide):
    today = date.today().isoformat()
    long = wide.reset_index().melt(id_vars="index", var_name="metric", value_name="value").dropna()
    long.columns = ["symbol", "metric", "value"]
    long["value"] = long["value"].astype(float)
    # upsert first, then drop stale rows -> the app never sees an empty metrics table
    db.upsert("metrics", long.assign(as_of=today).to_dict("records"))
    db.execute("DELETE FROM metrics WHERE as_of < ?", (today,))
    keep = long[(long.metric.str.startswith("score_") & ~long.metric.str.startswith("score_overall_")) | long.metric.isin(
        ["piotroski", "roce_pct", "pe", "altman_z_em", "debt_equity", "red_flag_count", "pledge_pct", "promoter_pct"])]
    db.upsert("metrics_history", keep.assign(date=today)[["symbol", "date", "metric", "value"]].to_dict("records"))
    _hist.clear()
    db.set_meta("metrics")


def load_wide():
    df = db.query("SELECT symbol, metric, value FROM metrics")
    if df.empty:
        return pd.DataFrame()
    w = df.pivot_table(index="symbol", columns="metric", values="value", aggfunc="last")
    comp = db.query("SELECT symbol, name, industry FROM companies").set_index("symbol")
    return comp.join(w, how="right")


_hist = {}


def history_metric(symbol, metric, days=40):
    """Recent history of one metric. Loaded once per process (one query instead of thousands)."""
    if "df" not in _hist:
        h = db.query("SELECT symbol, metric, date, value FROM metrics_history WHERE date >= date('now','-60 days') ORDER BY date")
        _hist["df"] = {k: g[["date", "value"]].reset_index(drop=True) for k, g in h.groupby(["symbol", "metric"])}
    g = _hist["df"].get((symbol, metric))
    if g is None:
        return pd.DataFrame(columns=["date", "value"])
    cut = (date.today() - timedelta(days=days)).isoformat()
    return g[g.date >= cut].reset_index(drop=True)
