"""Formula screener (Section 4.4), e.g.  ROCE > 20 AND Debt/Equity < 0.5 AND Sales CAGR 3Y > 15 AND Pledge = 0"""
import re

import pandas as pd

from . import db

ALIASES = {
    "Price": "price", "Market cap": "mcap_cr", "Mcap": "mcap_cr", "PE": "pe", "P/E": "pe", "PB": "pb", "P/B": "pb",
    "PS": "ps", "EV/EBITDA": "ev_ebitda", "EV/Sales": "ev_sales", "PEG": "peg", "Earnings yield": "earnings_yield_pct",
    "Dividend yield": "dividend_yield_pct", "FCF yield": "fcf_yield_pct", "Graham number": "graham_number",
    "Graham upside": "graham_upside_pct", "DCF upside": "dcf_upside_pct", "Implied growth": "implied_growth_pct",
    "PE vs median": "pe_vs_median_pct", "PE 5Y median": "pe_5y_median",
    "ROE": "roe_pct", "ROCE": "roce_pct", "ROIC": "roic_pct", "ROA": "roa_pct", "Gross margin": "gross_margin_pct",
    "EBITDA margin": "ebitda_margin_pct", "OPM": "op_margin_pct", "Operating margin": "op_margin_pct",
    "Net margin": "net_margin_pct", "Margin stability": "op_margin_std",
    "Sales growth": "rev_growth_yoy_pct", "Sales CAGR 3Y": "rev_cagr_3y_pct", "Sales CAGR 5Y": "rev_cagr_3y_pct",
    "Revenue CAGR 3Y": "rev_cagr_3y_pct", "Profit growth": "profit_growth_yoy_pct", "Profit CAGR 3Y": "profit_cagr_3y_pct",
    "EPS CAGR 3Y": "eps_cagr_3y_pct", "EBITDA CAGR 3Y": "ebitda_cagr_3y_pct", "Book value CAGR": "bv_cagr_pct",
    "Growth consistency": "growth_consistency", "Sales YoY Q": "rev_yoy_q_pct", "PAT YoY Q": "pat_yoy_q_pct",
    "Sales QoQ": "rev_qoq_pct", "PAT QoQ": "pat_qoq_pct",
    "Debt/Equity": "debt_equity", "D/E": "debt_equity", "Net debt/EBITDA": "net_debt_ebitda",
    "Interest coverage": "interest_coverage", "Current ratio": "current_ratio", "Quick ratio": "quick_ratio",
    "Altman Z": "altman_z_em", "CFO/PAT": "cfo_pat", "CFO/EBITDA": "cfo_ebitda", "FCF": "fcf_cr",
    "Capex intensity": "capex_intensity_pct", "Accruals": "accruals_ratio", "Debtor days": "debtor_days",
    "Inventory days": "inventory_days", "Payable days": "payable_days", "CCC": "cash_conversion_cycle",
    "Asset turnover": "asset_turnover", "Promoter holding": "promoter_pct", "Promoter change": "promoter_chg_qoq",
    "Pledge": "pledge_pct", "Insider net 3M": "insider_net_3m_cr", "Insider net 12M": "insider_net_12m_cr",
    "Dilution": "dilution_pct", "Return 1M": "ret_1m", "Return 3M": "ret_3m", "Return 6M": "ret_6m",
    "Return 12M": "ret_12m", "RS 12M": "rs_12m", "Distance from 52W high": "dist_52wh_pct", "Volatility": "volatility_pct",
    "Beta": "beta", "ADTV": "adtv_cr", "Delivery": "deliv_pct_20d", "Piotroski": "piotroski", "Beneish": "beneish_m",
    "Magic rank": "magic_formula_rank", "Graham criteria": "graham_criteria", "Red flags": "red_flag_count",
    "Quality score": "score_quality", "Growth score": "score_growth", "Value score": "score_value",
    "Momentum score": "score_momentum", "Safety score": "score_safety", "Governance score": "score_governance",
    "Sentiment score": "score_sentiment", "Overall score": "score_overall", "Sentiment": "sentiment_30d",
    "Size": "size_bucket", "GNPA": "gross_npa_pct", "NNPA": "net_npa_pct", "Value zone": "zone_code",
    "Expected return 30D": "exp_ret_30d", "Expected return 90D": "exp_ret_90d", "Sharpe": "sharpe",
    "Max drawdown": "max_drawdown_pct",
}

PRESETS = {
    "Quality compounders": "ROCE > 20 AND ROE > 18 AND Sales CAGR 3Y > 12 AND Debt/Equity < 0.5 AND CFO/PAT > 0.8",
    "Debt-free growth": "Debt/Equity < 0.1 AND Sales CAGR 3Y > 15 AND Profit CAGR 3Y > 15",
    "Turnaround": "PAT YoY Q > 50 AND Sales YoY Q > 10 AND Piotroski >= 6 AND Profit growth > 30",
    "High dividend": "Dividend yield > 3 AND ROE > 12 AND Debt/Equity < 1",
    "Coffee-can (approx.)": "Sales CAGR 3Y > 10 AND ROCE > 15 AND Growth consistency >= 3 AND Market cap > 1000",
    "Low P/E high ROE": "PE > 0 AND PE < 15 AND ROE > 18",
    "Magic formula top 30": "Magic rank <= 30 AND Market cap > 500",
    "Graham defensive": "Graham criteria >= 6",
    "Clean high quality": "Quality score > 70 AND Governance score > 60 AND Red flags = 0",
    "Undervalued vs own history": "PE vs median < -25 AND Quality score > 50",
}

_ALLOWED = re.compile(r"^[\s\w`.()<>=!+\-*/]*$")


def to_expr(formula):
    expr = formula
    for alias in sorted(ALIASES, key=len, reverse=True):
        expr = re.sub(r"(?<![\w`])" + re.escape(alias) + r"(?![\w`])", f"`{ALIASES[alias]}`", expr, flags=re.I)
    expr = re.sub(r"\bAND\b", " and ", expr, flags=re.I)
    expr = re.sub(r"\bOR\b", " or ", expr, flags=re.I)
    expr = re.sub(r"\bNOT\b", " not ", expr, flags=re.I)
    expr = re.sub(r"(?<![<>=!])=(?!=)", "==", expr)
    if not _ALLOWED.match(expr) or "__" in expr:
        raise ValueError("Formula contains unsupported characters")
    return expr


def run(formula, wide):
    expr = to_expr(formula)
    cols = re.findall(r"`([^`]+)`", expr)
    df = wide.copy()
    for c in cols:
        if c not in df:
            df[c] = float("nan")
    # bare words left over that are not keywords -> raw metric names
    for w in re.findall(r"(?<![`\w])([a-z_][a-z0-9_]*)(?![`\w])", re.sub(r"`[^`]+`", "", expr)):
        if w not in ("and", "or", "not") and w not in df:
            raise ValueError(f"Unknown field: {w}")
    return df.query(expr, engine="python")


def update_saved_screens(wide):
    """Recompute saved screens, return list of (screen, symbol, 'enter'|'exit')."""
    screens = db.query("SELECT name, formula, alert FROM saved_screens")
    changes = []
    for name, formula, alert in screens.itertuples(index=False):
        try:
            now = set(run(formula, wide).index)
        except Exception:
            continue
        before = set(db.query("SELECT symbol FROM screen_members WHERE name=?", (name,)).symbol)
        first_run = not before and not db.query("SELECT 1 FROM meta WHERE key=?", (f"screen:{name}",)).shape[0]
        if alert and not first_run:
            changes += [(name, s, "enter") for s in now - before] + [(name, s, "exit") for s in before - now]
        with db.conn() as c:
            for s in before - now:
                c.execute("DELETE FROM screen_members WHERE name=? AND symbol=?", (name, s))
        db.upsert("screen_members", [{"name": name, "symbol": s} for s in now - before], replace=False)
        db.set_meta(f"screen:{name}")
    return changes
