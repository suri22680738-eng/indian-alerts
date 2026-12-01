"""Ingestion jobs - one function per source (blueprint Section 6.1 / 8)."""
import hashlib
import logging
from datetime import date, datetime, timedelta

import pandas as pd

from . import db, nlp
from .config import UNIVERSE
from .sources import nse, news, yahoo

log = logging.getLogger("ingest")
TODAY = lambda: date.today().isoformat()  # noqa: E731


def _isin_map():
    df = db.query("SELECT symbol, isin, name FROM companies")
    return {i[:7]: s for s, i in zip(df["symbol"], df["isin"]) if i}, {(n or "").lower(): s for s, n in zip(df["symbol"], df["name"])}


def tracked_symbols():
    """Watchlist + portfolio symbols (always in universe, get extra news coverage)."""
    df = db.query("SELECT symbol FROM watchlists UNION SELECT symbol FROM portfolio")
    return df.symbol.tolist()


# ---------------- master ----------------
def update_universe():
    eq = nse.equity_list()
    eq = eq[eq["SERIES"].isin(["EQ", "BE", "BZ", "SM", "ST"])]
    n500 = nse.nifty500()
    ind = dict(zip(n500["Symbol"], n500["Industry"])) if n500 is not None else {}
    existing = db.query("SELECT symbol, sector FROM companies")
    sector_known = dict(zip(existing.symbol, existing.sector))
    tracked = set(tracked_symbols())
    if UNIVERSE == "all":
        uni = set(eq[eq["SERIES"].isin(["EQ", "BE"])]["SYMBOL"])
    elif UNIVERSE == "watchlist":
        uni = set()
    else:
        uni = set(ind)
    uni |= tracked
    rows = []
    for r in eq.to_dict("records"):
        sym = r["SYMBOL"]
        rows.append({"symbol": sym, "name": r["NAME OF COMPANY"], "isin": r["ISIN NUMBER"], "series": r["SERIES"],
                     "industry": ind.get(sym) or sector_known.get(sym), "sector": ind.get(sym) or sector_known.get(sym),
                     "listing_date": nse.iso(r["DATE OF LISTING"]), "face_value": nse.num(r["FACE VALUE"]),
                     "in_universe": int(sym in uni)})
    db.upsert("companies", rows)
    db.set_meta("universe")
    log.info("universe: %d companies, %d in universe", len(rows), len(uni))
    return len(uni)


# ---------------- prices ----------------
def update_prices(full=False):
    syms = db.universe()
    have = db.query("SELECT COUNT(*) n FROM prices_daily").n.iloc[0]
    period = "5y" if (full or have == 0) else "1mo"
    df = yahoo.history(syms, period=period)
    if not df.empty:
        rows = df.to_dict("records")
        with db.conn() as c:
            c.executemany("""INSERT INTO prices_daily(symbol,date,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(symbol,date) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low,
                close=excluded.close, volume=excluded.volume""",
                          [(r["symbol"], r["date"], r["open"], r["high"], r["low"], r["close"], r["volume"]) for r in rows])
    idx = yahoo.index_history("^NSEI", period=period)
    db.upsert("prices_daily", [{"symbol": "^NIFTY50", "date": d, "close": float(v)} for d, v in idx.items()])
    db.set_meta("prices")
    log.info("prices: %d rows (%s)", len(df), period)


def update_delivery(days=10):
    """Delivery % from NSE bhavcopy (Yahoo does not have it)."""
    uni = set(db.universe())
    n = 0
    for k in range(days):
        d = date.today() - timedelta(days=k)
        if d.weekday() >= 5:
            continue
        b = nse.bhavcopy(d)
        if b is None:
            continue
        b = b[b["SERIES"].isin(["EQ", "BE"]) & b["SYMBOL"].isin(uni)]
        with db.conn() as c:
            for r in b.itertuples(index=False):
                dp = nse.num(r.DELIV_PER)
                ds = d.isoformat()
                c.execute("""INSERT INTO prices_daily(symbol,date,open,high,low,close,volume,deliv_pct) VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(symbol,date) DO UPDATE SET deliv_pct=excluded.deliv_pct""",
                          (r.SYMBOL, ds, nse.num(r.OPEN_PRICE), nse.num(r.HIGH_PRICE), nse.num(r.LOW_PRICE),
                           nse.num(r.CLOSE_PRICE), nse.num(r.TTL_TRD_QNTY), dp))
                n += 1
    db.set_meta("delivery")
    log.info("delivery: %d rows", n)


# ---------------- fundamentals ----------------
def _store_financials(symbol, rows, source):
    """Point-in-time insert: add a row only when the value is new or changed (restatement)."""
    if not rows:
        return 0
    latest = db.query("""SELECT freq, period_end, item, value FROM financials f WHERE symbol=? AND as_of =
        (SELECT MAX(as_of) FROM financials g WHERE g.symbol=f.symbol AND g.freq=f.freq AND g.period_end=f.period_end AND g.item=f.item)""",
                      (symbol,))
    cur = {(r.freq, r.period_end, r.item): r.value for r in latest.itertuples(index=False)}
    new = []
    for r in rows:
        old = cur.get((r["freq"], r["period_end"], r["item"]))
        if old is None or (abs(r["value"] - old) > max(1.0, abs(old) * 0.005)):
            new.append(dict(r, symbol=symbol, source=source, as_of=TODAY()))
    return db.upsert("financials", new)


def update_fundamentals(symbols=None, max_age_days=7):
    symbols = symbols or db.universe()
    info = db.query("SELECT symbol, updated FROM company_info")
    fresh = {s for s, u in zip(info.symbol, info.updated) if u and u >= (date.today() - timedelta(days=max_age_days)).isoformat()}
    todo = [s for s in symbols if s not in fresh]
    log.info("fundamentals: %d to refresh", len(todo))
    for i, s in enumerate(todo, 1):
        try:
            rows, inf = yahoo.fundamentals(s)
            n = _store_financials(s, rows, "yahoo")
            db.upsert("company_info", [dict(inf, symbol=s, updated=TODAY())])
            if i % 25 == 0:
                log.info("  %d/%d (%s +%d rows)", i, len(todo), s, n)
        except Exception as e:
            log.warning("fundamentals %s: %s", s, e)
    db.set_meta("fundamentals")


NSE_RESULT_ITEMS = {
    "revenue": ["re_net_sale"], "total_income": ["re_total_inc", "re_tot_inc"],
    "net_income": ["re_con_pro_loss", "re_net_profit", "re_proloss_ord_act"],
    "pbt": ["re_pro_loss_bef_tax"], "interest_expense": ["re_int_new", "re_int_expd"],
    "depreciation": ["re_depr_und_exp"], "staff_cost": ["re_staff_cost"], "total_expense": ["re_oth_tot_exp"],
    "other_income": ["re_oth_inc_new", "re_oth_inc"], "tax": ["re_tax"],
    "eps": ["re_dilut_eps_for_cont_dic_opr", "re_diluted_eps", "re_basic_eps_for_cont_dic_opr", "re_basic_eps"],
    "gross_npa_pct": ["re_grs_npa_per", "re_per_grs_npa"], "net_npa_pct": ["re_net_npa_per"],
    "car_pct": ["re_cap_ade_rat"], "interest_earned": ["re_int_earned"],
}
NOT_LAKH = {"eps", "gross_npa_pct", "net_npa_pct", "car_pct"}


def update_nse_results(symbols=None):
    """Latest 5 quarters straight from XBRL results filed on NSE (source of truth)."""
    symbols = symbols or db.universe()
    for s in symbols:
        try:
            data = nse.results_comparison(s)
        except Exception as e:
            log.warning("results %s: %s", s, e)
            continue
        rows = []
        for q in data or []:
            if not isinstance(q, dict):
                continue
            pe = nse.iso(q.get("re_to_dt"))
            if not pe:
                continue
            for item, keys in NSE_RESULT_ITEMS.items():
                for k in keys:
                    v = nse.num(q.get(k))
                    if v is not None:
                        rows.append({"freq": "QN", "period_end": pe, "item": item,
                                     "value": v if item in NOT_LAKH else v * 1e5})
                        break
        _store_financials(s, rows, "nse-xbrl")
    db.set_meta("nse_results")


# ---------------- ownership ----------------
def update_shareholding(symbols=None):
    symbols = symbols or db.universe()
    for s in symbols:
        sh = nse.shareholding(s)
        rows = [{"symbol": s, "date": nse.iso(x.get("date")), "promoter_pct": nse.num(x.get("pr_and_prgrp")),
                 "public_pct": nse.num(x.get("public_val")), "emp_trust_pct": nse.num(x.get("employeeTrusts")),
                 "broadcast": nse.iso(x.get("broadcastDate"))} for x in sh if x.get("date")]
        db.upsert("shareholding", rows)
        pl = nse.pledges(s)
        db.upsert("pledges", [{"symbol": s, "shp_date": nse.iso(x.get("shp")),
                               "promoter_pct": nse.num(x.get("percPromoterHolding")),
                               "pledged_of_promoter": nse.num(x.get("percPromoterShares")),
                               "pledged_of_total": nse.num(x.get("percTotShares")),
                               "broadcast": nse.iso(x.get("broadcastDt"))} for x in pl])
    db.set_meta("shareholding")


def update_insider(days=30):
    data = nse.insider_trades(from_d=nse.recent_days(days))
    rows = []
    for x in data:
        buy, sell = nse.num(x.get("buyValue")) or 0, nse.num(x.get("sellValue")) or 0
        tt = (x.get("tdpTransactionType") or "").lower()
        side = "BUY" if ("buy" in tt or "acq" in tt or buy > sell) else ("SELL" if ("sell" in tt or "disp" in tt or sell > 0) else tt.upper())
        val = nse.num(x.get("secVal")) or max(buy, sell)
        rows.append({"id": str(x.get("did") or x.get("pid")) + "|" + str(x.get("acqName")), "symbol": x.get("symbol"),
                     "person": x.get("acqName"), "category": x.get("personCategory"), "side": side,
                     "qty": nse.num(x.get("secAcq")), "value": val, "mode": x.get("acqMode"),
                     "trade_date": nse.iso(x.get("acqtoDt") or x.get("acqfromDt")), "intim_date": nse.iso(x.get("intimDt"))})
    db.upsert("insider_trades", rows)
    sa = nse.sast(from_d=nse.recent_days(days))
    db.upsert("sast", [{"id": str(x.get("application_no")) + "|" + str(x.get("acquirerName")), "symbol": x.get("symbol"),
                        "acquirer": x.get("acquirerName"), "kind": x.get("acqSaleType"), "promoter": x.get("promoterType"),
                        "pct_after": nse.num(x.get("totAftShare")), "pct_change": nse.num(x.get("totAcqShare")),
                        "date": nse.iso(x.get("timestamp"))} for x in sa])
    db.set_meta("insider")


def update_deals():
    rows = []
    d = nse.large_deals()
    for key, kind in (("BULK_DEALS_DATA", "BULK"), ("BLOCK_DEALS_DATA", "BLOCK")):
        for x in d.get(key) or []:
            rows.append({"symbol": x.get("symbol"), "date": nse.iso(x.get("date")), "kind": kind,
                         "client": x.get("clientName"), "side": x.get("buySell"), "qty": nse.num(x.get("qty")),
                         "price": nse.num(x.get("watp"))})
    for path, kind in (("content/equities/bulk.csv", "BULK"), ("content/equities/block.csv", "BLOCK")):
        try:
            df = nse.archive_csv(path)
        except Exception:
            df = None
        if df is None:
            continue
        for r in df.itertuples(index=False):
            rows.append({"symbol": r[1], "date": nse.iso(r[0]), "kind": kind, "client": r[3], "side": r[4],
                         "qty": nse.num(r[5]), "price": nse.num(r[6])})
    db.upsert("deals", rows, replace=False)
    db.set_meta("deals")


# ---------------- events ----------------
def update_corporate_actions():
    data = nse.corporate_actions(from_d=nse.recent_days(30), to_d=date.today() + timedelta(days=60))
    db.upsert("corporate_actions", [{"symbol": x.get("symbol"), "ex_date": nse.iso(x.get("exDate")),
                                     "subject": x.get("subject"), "record_date": nse.iso(x.get("recDate"))} for x in data])
    db.set_meta("corporate_actions")


def update_board_meetings():
    rows = [{"symbol": x.get("bm_symbol"), "date": nse.iso(x.get("bm_date")), "purpose": x.get("bm_purpose"),
             "description": x.get("bm_desc")} for x in nse.board_meetings()]
    rows += [{"symbol": x.get("symbol"), "date": nse.iso(x.get("date")), "purpose": x.get("purpose"),
              "description": x.get("bm_desc")} for x in nse.event_calendar()]
    db.upsert("board_meetings", rows)
    db.set_meta("board_meetings")


def update_credit_ratings():
    by_isin, by_name = _isin_map()
    rows = []
    for x in nse.credit_ratings():
        sym = x.get("Symbol")
        if not sym or sym == "NOTLISTED":
            sym = by_isin.get((x.get("ISIN") or "")[:7]) or by_name.get((x.get("CompanyName") or "").lower())
        rows.append({"app_id": x.get("AppID"), "symbol": sym, "company": x.get("CompanyName"), "isin": x.get("ISIN"),
                     "agency": x.get("NameOfCRAgency"), "rating": x.get("CreditRating"),
                     "action": x.get("RatingAction") or x.get("SpecifyOthRatingActn"), "outlook": x.get("Outlook"),
                     "date": nse.iso(x.get("BroadcastDateTime"))})
    db.upsert("credit_ratings", rows, replace=False)
    db.set_meta("credit_ratings")


def update_surveillance():
    today = TODAY()
    rows = [{"symbol": x.get("symbol"), "kind": "ASM", "stage": x.get("asmSurvIndicator") or x.get("survCode"),
             "description": x.get("survDesc")} for x in nse.asm()]
    rows += [{"symbol": x.get("symbol"), "kind": "GSM", "stage": x.get("gsmStage"), "description": x.get("survDesc")}
             for x in nse.gsm()]
    if not rows:
        return
    # first ever load = baseline (no "newly added" alerts for stocks already under surveillance)
    if db.query("SELECT COUNT(*) n FROM surveillance").n.iloc[0] == 0:
        today = "1900-01-01"
    with db.conn() as c:
        for r in rows:
            c.execute("""INSERT INTO surveillance(symbol,kind,stage,description,first_seen,last_seen) VALUES(?,?,?,?,?,?)
                ON CONFLICT(symbol,kind,stage) DO UPDATE SET last_seen=excluded.last_seen, description=excluded.description""",
                      (r["symbol"], r["kind"], r["stage"], r["description"], today, TODAY()))
    db.set_meta("surveillance")


def _ttm_revenue():
    df = db.query("""SELECT symbol, SUM(value) rev FROM (SELECT symbol, period_end, MAX(value) value FROM financials
        WHERE item='revenue' AND freq IN ('Q','QN') AND period_end >= date('now','-13 months') GROUP BY symbol, period_end)
        GROUP BY symbol""")
    return dict(zip(df.symbol, df.rev))


def update_announcements(days=1):
    data = nse.announcements(from_d=nse.recent_days(days), to_d=date.today())
    ttm = _ttm_revenue()
    rows = []
    for x in data:
        text = x.get("attchmntText") or ""
        cat = x.get("desc") or ""
        etype, _ = nlp.classify(text, cat)
        mat, _ = nlp.materiality(etype, text, ttm.get(x.get("symbol")))
        rows.append({"seq_id": x.get("seq_id"), "symbol": x.get("symbol"), "dt": nse.iso(x.get("an_dt")),
                     "category": cat, "text": text, "attachment": x.get("attchmntFile"), "event_type": etype,
                     "sentiment": nlp.sentiment(f"{cat}. {text}"), "materiality": mat})
    n = db.upsert("announcements", rows, replace=False)
    db.set_meta("announcements")
    log.info("announcements: %d fetched, %d new", len(rows), n)
    return n


def update_news(google_for_tracked=True):
    items = news.fetch_feeds()
    if google_for_tracked:
        names = db.query("SELECT symbol, name FROM companies WHERE symbol IN (SELECT symbol FROM watchlists UNION SELECT symbol FROM portfolio)")
        for sym, name in names.itertuples(index=False):
            q = '"' + nlp.re.sub(r"\s+(limited|ltd\.?)$", "", name, flags=nlp.re.I) + '"'
            for it in news.google_news(q):
                it["_force_symbol"] = sym
                items.append(it)
    ttm = _ttm_revenue()
    rows = []
    for it in items:
        text = f"{it['title']}. {nlp.re.sub('<[^>]+>', ' ', it.get('summary') or '')}"
        syms = nlp.link_entities(it["title"]) or nlp.link_entities(text)
        if it.get("_force_symbol") and it["_force_symbol"] not in syms:
            syms = [it["_force_symbol"]] + syms
        if not syms:
            syms = [None]  # market/macro news
        etype, _ = nlp.classify(text)
        sent = nlp.sentiment(it["title"])
        for s in syms[:3]:
            mat, _ = nlp.materiality(etype, text, ttm.get(s))
            rows.append({"id": hashlib.md5((it["id"] + str(s)).encode()).hexdigest(), "symbol": s, "title": it["title"],
                         "link": it["link"], "source": it["source"], "published": it["published"],
                         "summary": nlp.re.sub("<[^>]+>", " ", it.get("summary") or "")[:500], "sentiment": sent,
                         "event_type": etype, "materiality": mat,
                         "cluster": nlp.cluster_key(s, etype, it["title"], it["published"])})
    n = db.upsert("news", rows, replace=False)
    db.set_meta("news")
    log.info("news: %d items, %d new rows", len(items), n)
    return n


def refresh_symbols_with_new_filings(days=2):
    """After results / shareholding announcements, refresh those companies right away."""
    df = db.query("""SELECT DISTINCT symbol, event_type, category FROM announcements
                     WHERE dt >= date('now', ?) AND symbol IN (SELECT symbol FROM companies WHERE in_universe=1)""",
                  (f"-{days} days",))
    res = df[df.event_type == "results"].symbol.unique().tolist()
    shp = df[df.category.str.contains("Shareholding|Pledge|Encumbrance", case=False, na=False)].symbol.unique().tolist()
    if res:
        update_nse_results(res)
        update_fundamentals(res, max_age_days=0)
    if shp:
        update_shareholding(shp)
    return res, shp
