"""SQLite storage. Point-in-time: financial values are versioned by `as_of` (first date seen),
so restatements add rows instead of overwriting."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime

import pandas as pd

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies(
  symbol TEXT PRIMARY KEY, name TEXT, isin TEXT, series TEXT, industry TEXT, sector TEXT,
  listing_date TEXT, face_value REAL, in_universe INTEGER DEFAULT 0);

CREATE TABLE IF NOT EXISTS prices_daily(
  symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL,
  deliv_pct REAL, PRIMARY KEY(symbol, date));

CREATE TABLE IF NOT EXISTS financials(
  symbol TEXT, freq TEXT, period_end TEXT, item TEXT, value REAL, source TEXT, as_of TEXT,
  PRIMARY KEY(symbol, freq, period_end, item, as_of));

CREATE TABLE IF NOT EXISTS company_info(
  symbol TEXT PRIMARY KEY, market_cap REAL, shares_out REAL, dividend_yield REAL, beta REAL,
  inst_pct REAL, yf_sector TEXT, yf_industry TEXT, updated TEXT);

CREATE TABLE IF NOT EXISTS shareholding(
  symbol TEXT, date TEXT, promoter_pct REAL, public_pct REAL, emp_trust_pct REAL, broadcast TEXT,
  PRIMARY KEY(symbol, date));

CREATE TABLE IF NOT EXISTS pledges(
  symbol TEXT, shp_date TEXT, promoter_pct REAL, pledged_of_promoter REAL, pledged_of_total REAL,
  broadcast TEXT, PRIMARY KEY(symbol, shp_date, broadcast));

CREATE TABLE IF NOT EXISTS insider_trades(
  id TEXT PRIMARY KEY, symbol TEXT, person TEXT, category TEXT, side TEXT, qty REAL, value REAL,
  mode TEXT, trade_date TEXT, intim_date TEXT);

CREATE TABLE IF NOT EXISTS sast(
  id TEXT PRIMARY KEY, symbol TEXT, acquirer TEXT, kind TEXT, promoter TEXT, pct_after REAL,
  pct_change REAL, date TEXT);

CREATE TABLE IF NOT EXISTS deals(
  symbol TEXT, date TEXT, kind TEXT, client TEXT, side TEXT, qty REAL, price REAL,
  PRIMARY KEY(symbol, date, kind, client, side, qty));

CREATE TABLE IF NOT EXISTS corporate_actions(
  symbol TEXT, ex_date TEXT, subject TEXT, record_date TEXT, PRIMARY KEY(symbol, ex_date, subject));

CREATE TABLE IF NOT EXISTS board_meetings(
  symbol TEXT, date TEXT, purpose TEXT, description TEXT, PRIMARY KEY(symbol, date, purpose));

CREATE TABLE IF NOT EXISTS announcements(
  seq_id TEXT PRIMARY KEY, symbol TEXT, dt TEXT, category TEXT, text TEXT, attachment TEXT,
  event_type TEXT, sentiment REAL, materiality REAL);

CREATE TABLE IF NOT EXISTS credit_ratings(
  app_id TEXT PRIMARY KEY, symbol TEXT, company TEXT, isin TEXT, agency TEXT, rating TEXT,
  action TEXT, outlook TEXT, date TEXT);

CREATE TABLE IF NOT EXISTS surveillance(
  symbol TEXT, kind TEXT, stage TEXT, description TEXT, first_seen TEXT, last_seen TEXT,
  PRIMARY KEY(symbol, kind, stage));

CREATE TABLE IF NOT EXISTS news(
  id TEXT PRIMARY KEY, symbol TEXT, title TEXT, link TEXT, source TEXT, published TEXT,
  summary TEXT, sentiment REAL, event_type TEXT, materiality REAL, cluster TEXT);

CREATE TABLE IF NOT EXISTS metrics(
  symbol TEXT, metric TEXT, value REAL, as_of TEXT, PRIMARY KEY(symbol, metric));

CREATE TABLE IF NOT EXISTS metrics_history(
  symbol TEXT, date TEXT, metric TEXT, value REAL, PRIMARY KEY(symbol, date, metric));

CREATE TABLE IF NOT EXISTS watchlists(
  name TEXT, symbol TEXT, note TEXT, target_price REAL, PRIMARY KEY(name, symbol));

CREATE TABLE IF NOT EXISTS portfolio(
  symbol TEXT PRIMARY KEY, qty REAL, avg_price REAL, buy_date TEXT);

CREATE TABLE IF NOT EXISTS saved_screens(
  name TEXT PRIMARY KEY, formula TEXT, alert INTEGER DEFAULT 1);

CREATE TABLE IF NOT EXISTS screen_members(
  name TEXT, symbol TEXT, PRIMARY KEY(name, symbol));

CREATE TABLE IF NOT EXISTS alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, dedup_key TEXT UNIQUE, symbol TEXT, rule TEXT,
  category TEXT, priority TEXT, title TEXT, why TEXT, numbers TEXT, source TEXT,
  created_at TEXT, price_at_alert REAL, sent INTEGER DEFAULT 0, in_digest INTEGER DEFAULT 0,
  ret_1d REAL, ret_1m REAL, ret_3m REAL);

CREATE TABLE IF NOT EXISTS mutes(
  symbol TEXT DEFAULT '*', rule TEXT DEFAULT '*', PRIMARY KEY(symbol, rule));

CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


def connect():
    con = sqlite3.connect(DB_PATH, timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    return con


@contextmanager
def conn():
    con = connect()
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)


def upsert(table, rows, replace=True):
    """Insert a list of dicts. replace=True -> INSERT OR REPLACE, else INSERT OR IGNORE."""
    if not rows:
        return 0
    cols = list(rows[0].keys())
    verb = "REPLACE" if replace else "IGNORE"
    sql = f"INSERT OR {verb} INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})"
    with conn() as c:
        before = c.total_changes
        c.executemany(sql, [tuple(r.get(k) for k in cols) for r in rows])
        return c.total_changes - before


def query(sql, params=()):
    with conn() as c:
        return pd.read_sql_query(sql, c, params=params)


def execute(sql, params=()):
    with conn() as c:
        c.execute(sql, params)


def set_meta(key, value=None):
    execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
            (key, value or datetime.now().isoformat(timespec="seconds")))


def get_meta(key):
    df = query("SELECT value FROM meta WHERE key=?", (key,))
    return df.value.iloc[0] if len(df) else None


def universe():
    return query("SELECT symbol FROM companies WHERE in_universe=1 ORDER BY symbol").symbol.tolist()
