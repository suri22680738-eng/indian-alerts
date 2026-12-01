"""Yahoo Finance via yfinance (free): adjusted price history + ~5y annual / ~7q quarterly statements."""
import time

import pandas as pd
import yfinance as yf

# Our internal item names -> candidate Yahoo row labels (first found wins)
ITEMS = {
    "revenue": ["Total Revenue", "Operating Revenue"],
    "cogs": ["Cost Of Revenue", "Reconciled Cost Of Revenue"],
    "gross_profit": ["Gross Profit"],
    "ebitda": ["EBITDA", "Normalized EBITDA"],
    "ebit": ["EBIT", "Operating Income"],
    "operating_income": ["Operating Income", "Total Operating Income As Reported"],
    "interest_expense": ["Interest Expense", "Interest Expense Non Operating"],
    "pbt": ["Pretax Income"],
    "tax": ["Tax Provision"],
    "net_income": ["Net Income Common Stockholders", "Net Income",
                   "Net Income From Continuing Operation Net Minority Interest"],
    "eps": ["Diluted EPS", "Basic EPS"],
    "depreciation": ["Reconciled Depreciation", "Depreciation And Amortization"],
    "sga": ["Selling General And Administration"],
    "total_assets": ["Total Assets"],
    "current_assets": ["Current Assets"],
    "current_liabilities": ["Current Liabilities"],
    "total_liabilities": ["Total Liabilities Net Minority Interest"],
    "equity": ["Stockholders Equity", "Common Stock Equity"],
    "total_debt": ["Total Debt"],
    "cash": ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"],
    "receivables": ["Accounts Receivable", "Receivables"],
    "inventory": ["Inventory"],
    "payables": ["Accounts Payable", "Payables"],
    "ppe": ["Net PPE"],
    "retained_earnings": ["Retained Earnings"],
    "shares": ["Ordinary Shares Number", "Share Issued"],
    "working_capital": ["Working Capital"],
    "invested_capital": ["Invested Capital"],
    "cfo": ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"],
    "capex": ["Capital Expenditure", "Capital Expenditure Reported"],
    "fcf": ["Free Cash Flow"],
    "dividends_paid": ["Cash Dividends Paid", "Common Stock Dividend Paid"],
}


def ticker(symbol):
    return f"{symbol}.NS"


def _extract(frames, freq):
    rows = []
    for df in frames:
        if df is None or df.empty:
            continue
        for item, labels in ITEMS.items():
            for lab in labels:
                if lab in df.index:
                    for col, v in df.loc[lab].items():
                        if pd.notna(v):
                            rows.append({"freq": freq, "period_end": pd.Timestamp(col).date().isoformat(),
                                         "item": item, "value": float(v)})
                    break
    # dedupe (an item may appear in two statements) - keep first
    seen, out = set(), []
    for r in rows:
        k = (r["freq"], r["period_end"], r["item"])
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def fundamentals(symbol):
    """Returns (rows, info dict). rows: list of {freq, period_end, item, value} with values in Rs."""
    t = yf.Ticker(ticker(symbol))
    annual = _extract([t.income_stmt, t.balance_sheet, t.cashflow], "A")
    quarterly = _extract([t.quarterly_income_stmt, t.quarterly_balance_sheet, t.quarterly_cashflow], "Q")
    try:
        i = t.info or {}
    except Exception:
        i = {}
    info = {
        "market_cap": i.get("marketCap"), "shares_out": i.get("sharesOutstanding"),
        "dividend_yield": i.get("dividendYield"), "beta": i.get("beta"),
        "inst_pct": i.get("heldPercentInstitutions"), "yf_sector": i.get("sector"),
        "yf_industry": i.get("industry"),
    }
    # Some Indian companies (e.g. ADR filers like Infosys) report to Yahoo in USD -> convert to INR
    cur = (i.get("financialCurrency") or "INR").upper()
    if cur != "INR":
        fx = fx_rate(cur)
        if fx:
            for r in annual + quarterly:
                if r["item"] != "shares":
                    r["value"] *= fx
    return annual + quarterly, info


_fx_cache = {}


def fx_rate(cur):
    if cur not in _fx_cache:
        try:
            _fx_cache[cur] = float(yf.Ticker(f"{cur}INR=X").fast_info["lastPrice"])
        except Exception:
            _fx_cache[cur] = None
    return _fx_cache[cur]


def history(symbols, period="2y"):
    """Batch download adjusted OHLCV. Returns long DataFrame symbol,date,open,high,low,close,volume."""
    out = []
    for i in range(0, len(symbols), 100):
        chunk = symbols[i:i + 100]
        df = yf.download([ticker(s) for s in chunk], period=period, auto_adjust=True,
                         group_by="ticker", progress=False, threads=True)
        if df is None or df.empty:
            continue
        for s in chunk:
            tk = ticker(s)
            if isinstance(df.columns, pd.MultiIndex):
                if tk not in df.columns.get_level_values(0):
                    continue
                d = df[tk]
            else:
                d = df
            d = d.dropna(subset=["Close"])
            if d.empty:
                continue
            d = d.reset_index().rename(columns=str.lower)
            d["symbol"] = s
            d["date"] = pd.to_datetime(d["date"]).dt.date.astype(str)
            out.append(d[["symbol", "date", "open", "high", "low", "close", "volume"]])
        time.sleep(1)
    return pd.concat(out) if out else pd.DataFrame()


def index_history(index="^NSEI", period="2y"):
    df = yf.download(index, period=period, auto_adjust=True, progress=False)
    if df is None or df.empty:
        return pd.Series(dtype=float)
    close = df["Close"]
    if isinstance(close, pd.DataFrame):
        close = close.iloc[:, 0]
    close.index = pd.to_datetime(close.index).date.astype(str)
    return close
