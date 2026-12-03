"""Storage: SQLite locally, or PostgreSQL (e.g. Supabase) when DATABASE_URL is set.
Point-in-time: financial values are versioned by `as_of` (first date seen), so restatements add rows
instead of overwriting. The code is written in SQLite dialect; `_pg_sql` translates it for PostgreSQL."""
import math
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime

import numpy as np
import pandas as pd

from .config import DB_PATH, get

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

CREATE TABLE IF NOT EXISTS forecasts(
  symbol TEXT, horizon TEXT, as_of TEXT, data TEXT, PRIMARY KEY(symbol, horizon));

CREATE TABLE IF NOT EXISTS model_perf(
  horizon TEXT, model TEXT, run_at TEXT, chosen INTEGER, validated INTEGER, data TEXT, PRIMARY KEY(horizon, model));

CREATE TABLE IF NOT EXISTS ai_notes(
  symbol TEXT PRIMARY KEY, note TEXT, watch TEXT, generated_at TEXT, model TEXT);

CREATE TABLE IF NOT EXISTS zones(
  symbol TEXT PRIMARY KEY, as_of TEXT, zone TEXT, prev_zone TEXT, changed_on TEXT, data TEXT);
"""

# columns added after the first release (created on existing databases by init())
MIGRATIONS = {
    "news": {"ai_summary": "TEXT", "ai_checked": "INTEGER"},
    "announcements": {"ai_summary": "TEXT", "ai_checked": "INTEGER"},
}


PKS = {
    "companies": ["symbol"], "prices_daily": ["symbol", "date"], "financials": ["symbol", "freq", "period_end", "item", "as_of"],
    "company_info": ["symbol"], "shareholding": ["symbol", "date"], "pledges": ["symbol", "shp_date", "broadcast"],
    "insider_trades": ["id"], "sast": ["id"], "deals": ["symbol", "date", "kind", "client", "side", "qty"],
    "corporate_actions": ["symbol", "ex_date", "subject"], "board_meetings": ["symbol", "date", "purpose"],
    "announcements": ["seq_id"], "credit_ratings": ["app_id"], "surveillance": ["symbol", "kind", "stage"],
    "news": ["id"], "metrics": ["symbol", "metric"], "metrics_history": ["symbol", "date", "metric"],
    "watchlists": ["name", "symbol"], "portfolio": ["symbol"], "saved_screens": ["name"],
    "screen_members": ["name", "symbol"], "alerts": ["dedup_key"], "mutes": ["symbol", "rule"], "meta": ["key"],
    "forecasts": ["symbol", "horizon"], "model_perf": ["horizon", "model"], "ai_notes": ["symbol"],
    "zones": ["symbol"],
}

DATABASE_URL = get("DATABASE_URL")
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
PG_SCHEMA = "stockalert"  # own schema: not exposed by Supabase's public REST API


def _conflict(table, cols, replace, update_cols=None):
    pk = PKS[table]
    upd = update_cols if update_cols is not None else ([c for c in cols if c not in pk] if replace else [])
    if not upd:
        return f"ON CONFLICT ({','.join(pk)}) DO NOTHING"
    return f"ON CONFLICT ({','.join(pk)}) DO UPDATE SET " + ", ".join(f"{c}=excluded.{c}" for c in upd)


def _pg_sql(sql):
    """Translate the SQLite dialect used in this codebase to PostgreSQL."""
    s = sql.replace("%", "%%")
    s = re.sub(r"date\('now'\)", "to_char(current_date, 'YYYY-MM-DD')", s)
    s = re.sub(r"date\('now',\s*'([^']+)'\)", r"to_char(current_date + interval '\1', 'YYYY-MM-DD')", s)
    s = re.sub(r"date\('now',\s*\?\)", "to_char(current_date + cast(%s as interval), 'YYYY-MM-DD')", s)
    s = s.replace("?", "%s")
    s = re.sub(r"\bNOT LIKE\b", "NOT ILIKE", s)
    s = re.sub(r"(?<!NOT )\bLIKE\b", "ILIKE", s)
    m = re.match(r"\s*INSERT OR (REPLACE|IGNORE) INTO (\w+)\s*\(([^)]*)\)(.*)$", s, re.S)
    if m:
        verb, table, cols, rest = m.groups()
        s = f"INSERT INTO {table}({cols}){rest} " + _conflict(table, [c.strip() for c in cols.split(",")], verb == "REPLACE")
    return s


class _PGConn:
    """Minimal shim so callers can keep using SQLite-style SQL with `with db.conn() as c`."""

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        cur = self.raw.cursor()
        cur.execute(_pg_sql(sql), tuple(params))
        return cur

    def executemany(self, sql, seq):
        cur = self.raw.cursor()
        cur.executemany(_pg_sql(sql), [tuple(p) for p in seq])
        return cur

    def executescript(self, script):
        with self.raw.cursor() as cur:
            cur.execute(script)

    def commit(self):
        self.raw.commit()


_pg = None
_pg_last_use = 0.0


def _pg_connect():
    """One persistent connection per process (connecting through the pooler is slow). The pooler drops idle
    connections, so after a quiet period (e.g. model training) the connection is tested and re-opened."""
    global _pg, _pg_last_use
    import time as _t
    if _pg is not None and not (_pg.closed or _pg.broken) and _t.time() - _pg_last_use > 60:
        try:
            with _pg.cursor() as cur:
                cur.execute("SELECT 1")
            _pg.commit()
        except Exception:
            try:
                _pg.close()
            except Exception:
                pass
            _pg = None
    _pg_last_use = _t.time()
    if _pg is None or _pg.closed or _pg.broken:
        import psycopg
        _pg = psycopg.connect(DATABASE_URL, prepare_threshold=None, connect_timeout=30)
        with _pg.cursor() as cur:
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {PG_SCHEMA}")
            cur.execute(f"SET search_path TO {PG_SCHEMA}")
        _pg.commit()
    return _pg


def connect():
    if IS_PG:
        return _PGConn(_pg_connect())
    con = sqlite3.connect(DB_PATH, timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    return con


@contextmanager
def conn():
    con = connect()
    try:
        yield con
        con.commit()
    except Exception:
        if IS_PG:
            con.raw.rollback()
        raise
    finally:
        if not IS_PG:
            con.close()


def init():
    with conn() as c:
        if IS_PG:
            c.executescript(SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
                            .replace(" REAL", " DOUBLE PRECISION"))
        else:
            c.executescript(SCHEMA)
    for table, cols in MIGRATIONS.items():
        have = set(query(f"SELECT * FROM {table} LIMIT 0").columns)
        for col, typ in cols.items():
            if col not in have:
                execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def _clean(v):
    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def _pg_bulk(table, cols, rows, conflict_sql, returning=None):
    """Fast path: COPY rows into a temp table, then INSERT ... SELECT ... ON CONFLICT."""
    raw = _pg_connect()
    pk = PKS[table]
    try:
        with raw.cursor() as cur:
            # only the columns being written, no constraints (e.g. alerts.id is generated on the final insert)
            cur.execute(f"CREATE TEMP TABLE _bulk ON COMMIT DROP AS SELECT {','.join(cols)} FROM {table} WITH NO DATA")
            with cur.copy(f"COPY _bulk ({','.join(cols)}) FROM STDIN") as cp:
                for r in rows:
                    cp.write_row(r)
            # a single statement may not touch the same row twice -> de-duplicate on the primary key
            if set(pk) <= set(cols):
                sel = f"SELECT DISTINCT ON ({','.join(pk)}) {','.join(cols)} FROM _bulk"
            else:
                sel = f"SELECT {','.join(cols)} FROM _bulk"
            ret = f" RETURNING {returning}" if returning else ""
            cur.execute(f"INSERT INTO {table}({','.join(cols)}) {sel} {conflict_sql}{ret}")
            out = [r[0] for r in cur.fetchall()] if returning else cur.rowcount
        raw.commit()
        return out
    except Exception:
        raw.rollback()
        raise


def upsert(table, rows, replace=True, update_cols=None):
    """Insert a list of dicts. replace=True overwrites existing rows, False keeps them.
    update_cols: on conflict update only these columns."""
    if not rows:
        return 0
    cols = list(rows[0].keys())
    data = [tuple(_clean(r.get(k)) for k in cols) for r in rows]
    conflict = _conflict(table, cols, replace, update_cols)
    if IS_PG:
        return _pg_bulk(table, cols, data, conflict)
    sql = f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))}) {conflict}"
    with conn() as c:
        before = c.total_changes
        c.executemany(sql, data)
        return c.total_changes - before


def insert_new(table, rows, key):
    """Insert rows, skipping existing ones. Returns the `key` values actually inserted."""
    if not rows:
        return []
    cols = list(rows[0].keys())
    data = [tuple(_clean(r.get(k)) for k in cols) for r in rows]
    if IS_PG:
        return _pg_bulk(table, cols, data, f"ON CONFLICT ({','.join(PKS[table])}) DO NOTHING", returning=key)
    out = []
    with conn() as c:
        for r, d in zip(rows, data):
            cur = c.execute(f"INSERT OR IGNORE INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})", d)
            if cur.rowcount:
                out.append(r[key])
    return out


def query(sql, params=()):
    if IS_PG:
        raw = _pg_connect()
        try:
            with raw.cursor() as cur:
                cur.execute(_pg_sql(sql), tuple(params))
                df = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
            raw.commit()
        except Exception:
            raw.rollback()
            raise
        return df.infer_objects()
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


def has_data():
    try:
        return int(query("SELECT COUNT(*) AS n FROM metrics").n.iloc[0]) > 0
    except Exception:
        return False


def prune():
    """Keep the database small (Supabase free tier = 500 MB)."""
    execute("DELETE FROM news WHERE published < date('now','-180 days')")
    execute("DELETE FROM announcements WHERE event_type='other' AND dt < date('now','-120 days')")
    execute("DELETE FROM prices_daily WHERE date < date('now','-6 years')")
    execute("DELETE FROM alerts WHERE created_at < date('now','-2 years')")
    # metrics history: daily for 45 days, then weekly (Monday) snapshots
    dates = query("SELECT DISTINCT date FROM metrics_history WHERE date < date('now','-45 days')").date
    with conn() as c:
        for d in dates:
            if pd.Timestamp(d).weekday() != 0:
                c.execute("DELETE FROM metrics_history WHERE date=?", (d,))
