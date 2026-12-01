"""Free NSE public endpoints (website JSON APIs + nsearchives CSVs).

These are fine for personal use / prototyping. NSE rate-limits and its terms restrict commercial
reuse - switch to a licensed feed before offering this to the public (blueprint Section 2 & 9).
"""
import io
import time
from datetime import date, datetime, timedelta

import pandas as pd
import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
           "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.nseindia.com/"}
API = "https://www.nseindia.com/api/"
ARCH = "https://nsearchives.nseindia.com/"

_session = None
_last_call = 0.0
MIN_GAP = 0.35  # seconds between calls - be polite


def session():
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update(HEADERS)
    return _session


def _throttle():
    global _last_call
    wait = MIN_GAP - (time.time() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.time()


def api(path, retries=3):
    """GET an NSE JSON API path. Returns parsed JSON or None."""
    global _session
    for attempt in range(retries):
        _throttle()
        try:
            r = session().get(API + path, timeout=30)
            if r.status_code == 200 and r.text.strip().startswith(("{", "[")):
                return r.json()
        except (requests.RequestException, ValueError):
            pass
        _session = None  # fresh session/cookies on retry
        time.sleep(1.5 * (attempt + 1))
    return None


def archive_csv(path):
    _throttle()
    r = requests.get(ARCH + path, headers={"User-Agent": UA}, timeout=60)
    if r.status_code != 200 or not r.text.strip() or r.text.lstrip().startswith("<"):
        return None
    df = pd.read_csv(io.StringIO(r.text))
    df.columns = [c.strip() for c in df.columns]
    return df


def num(x):
    try:
        if x is None:
            return None
        s = str(x).replace(",", "").strip()
        if s in ("", "-", "NA", "nil", "Nil"):
            return None
        return float(s)
    except ValueError:
        return None


def iso(d, fmts=("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y", "%d-%m-%Y", "%d-%B-%Y",
                 "%d-%b-%Y, %H-%M", "%d%m%Y%H%M%S")):
    if not d or d == "-":
        return None
    d = str(d).strip()
    for f in fmts:
        try:
            dt = datetime.strptime(d.title() if "%b" in f else d, f)
            return dt.isoformat(sep=" ") if dt.time() != datetime.min.time() else dt.date().isoformat()
        except ValueError:
            continue
    return d


# ---------- master lists ----------
def equity_list():
    df = archive_csv("content/equities/EQUITY_L.csv")
    df.columns = [c.strip().upper() for c in df.columns]
    return df


def nifty500():
    return archive_csv("content/indices/ind_nifty500list.csv")


def bhavcopy(d: date):
    """Daily full bhavcopy incl. delivery %. Returns None on holidays."""
    try:
        df = archive_csv(f"products/content/sec_bhavdata_full_{d:%d%m%Y}.csv")
    except Exception:
        return None
    if df is None:
        return None
    for c in df.columns:
        if df[c].dtype == object:
            df[c] = df[c].astype(str).str.strip()
    return df


# ---------- corporate data ----------
def announcements(from_d: date = None, to_d: date = None, symbol=None):
    p = "corporate-announcements?index=equities"
    if from_d:
        p += f"&from_date={from_d:%d-%m-%Y}&to_date={(to_d or date.today()):%d-%m-%Y}"
    if symbol:
        p += f"&symbol={symbol}"
    return api(p) or []


def shareholding(symbol):
    return api(f"corporate-share-holdings-master?index=equities&symbol={symbol}") or []


def pledges(symbol):
    d = api(f"corporate-pledgedata?index=equities&symbol={symbol}")
    return (d or {}).get("data", [])


def insider_trades(symbol=None, from_d=None, to_d=None):
    p = "corporates-pit?index=equities"
    if symbol:
        p += f"&symbol={symbol}"
    if from_d:
        p += f"&from_date={from_d:%d-%m-%Y}&to_date={(to_d or date.today()):%d-%m-%Y}"
    d = api(p)
    return (d or {}).get("data", [])


def sast(from_d=None, to_d=None):
    p = "corporate-sast-reg29?index=equities"
    if from_d:
        p += f"&from_date={from_d:%d-%m-%Y}&to_date={(to_d or date.today()):%d-%m-%Y}"
    d = api(p)
    return (d or {}).get("data", [])


def corporate_actions(symbol=None, from_d=None, to_d=None):
    p = "corporates-corporateActions?index=equities"
    if symbol:
        p += f"&symbol={symbol}"
    if from_d:
        p += f"&from_date={from_d:%d-%m-%Y}&to_date={(to_d or date.today()):%d-%m-%Y}"
    return api(p) or []


def board_meetings():
    return api("corporate-board-meetings?index=equities") or []


def event_calendar():
    return api("event-calendar?index=equities") or []


def credit_ratings():
    return api("corporate-credit-rating?index=equities") or []


def asm():
    d = api("reportASM") or {}
    out = []
    for term in ("longterm", "shortterm"):
        out += [dict(x, term=term) for x in (d.get(term) or {}).get("data", [])]
    return out


def gsm():
    return api("reportGSM") or []


def large_deals():
    return api("snapshot-capital-market-largedeal") or {}


def results_comparison(symbol):
    """Last 5 quarters of results parsed from XBRL filings (values in Rs lakh)."""
    d = api(f"results-comparision?symbol={symbol}")
    return (d or {}).get("resCmpData") or []


def financial_results_list(symbol, period="Quarterly"):
    return api(f"corporates-financial-results?index=equities&period={period}&symbol={symbol}") or []


def recent_days(n):
    return date.today() - timedelta(days=n)
