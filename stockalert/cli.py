"""Command line: python -m stockalert.cli <command>

  setup            create DB, load universe, full backfill (first run; ~30-60 min for Nifty 500)
  daily            EOD job: prices, delivery, events, ownership, metrics, alerts
  intraday         announcements + news + alerts (run every few minutes in market hours)
  fundamentals     refresh financial statements (weekly)
  compute          recompute metrics + scores only
  alerts           evaluate alert rules and push
  digest [weekly]  send morning digest / weekend summary
  schedule         run everything on a schedule (leave running)
  watch SYMBOL [LIST] [TARGET]   add to a watchlist
  hold SYMBOL QTY AVG_PRICE      add a portfolio holding
  status           data freshness per source
  sync-config      load config/watchlist.csv + config/portfolio.csv into the DB
  export-site      write site/data/*.json for the GitHub Pages frontend
  train            walk-forward evaluation of the ML models, choose the best per horizon (weekly)
  forecast         30/90-day forecasts, Monte Carlo ranges, risk metrics, valuation ranges (daily)
  ai-notes         ChatGPT weekly note per stock (needs OPENAI_API_KEY)
  ai-usage         OpenAI spend this month
"""
import logging
import sys
import time
from datetime import datetime

from . import alerts, db, forecast, ingest, llm, metrics, ml, notify

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("cli")


def step(name, fn, *a, **k):
    t = time.time()
    try:
        r = fn(*a, **k)
        log.info("✓ %s (%.0fs)", name, time.time() - t)
        return r
    except Exception as e:
        log.exception("✗ %s failed: %s", name, e)


def setup():
    db.init()
    step("universe", ingest.update_universe)
    step("prices (5y)", ingest.update_prices, full=True)
    step("delivery %", ingest.update_delivery, days=25)
    step("surveillance", ingest.update_surveillance)
    step("announcements (7d)", ingest.update_announcements, days=7)
    step("board meetings", ingest.update_board_meetings)
    step("corporate actions", ingest.update_corporate_actions)
    step("credit ratings", ingest.update_credit_ratings)
    step("insider + SAST", ingest.update_insider, days=90)
    step("bulk/block deals", ingest.update_deals)
    step("news", ingest.update_news)
    step("fundamentals (Yahoo)", ingest.update_fundamentals)
    step("quarterly results (NSE XBRL)", ingest.update_nse_results)
    step("shareholding + pledges", ingest.update_shareholding)
    step("metrics + scores", metrics.compute_all)
    step("ML walk-forward training", ml.train_evaluate)
    step("forecasts", forecast.run_all)
    seed_screens()
    step("alerts", alerts.run)
    db.execute("UPDATE alerts SET sent=1")  # don't blast the backlog on first run
    log.info("Setup complete. Start the app with:  streamlit run app.py")


def seed_screens():
    from .screener import PRESETS
    if db.query("SELECT COUNT(*) n FROM saved_screens").n.iloc[0] == 0:
        db.upsert("saved_screens", [{"name": k, "formula": v, "alert": 1} for k, v in list(PRESETS.items())[:4]])
        alerts.screener.update_saved_screens(metrics.load_wide())


def daily():
    db.init()
    step("universe", ingest.update_universe)
    step("prices", ingest.update_prices)
    step("delivery %", ingest.update_delivery, days=5)
    step("surveillance", ingest.update_surveillance)
    step("announcements", ingest.update_announcements, days=2)
    step("board meetings", ingest.update_board_meetings)
    step("corporate actions", ingest.update_corporate_actions)
    step("credit ratings", ingest.update_credit_ratings)
    step("insider + SAST", ingest.update_insider, days=30)
    step("bulk/block deals", ingest.update_deals)
    step("refresh companies with new filings", ingest.refresh_symbols_with_new_filings)
    tracked = ingest.tracked_symbols()
    if tracked:
        step("shareholding (tracked)", ingest.update_shareholding, tracked)
    step("news", ingest.update_news)
    step("metrics + scores", metrics.compute_all)
    step("forecasts", forecast.run_all)
    run_alerts()
    step("alert outcomes", alerts.update_outcomes)
    step("prune old rows", db.prune)


def intraday():
    db.init()
    step("announcements", ingest.update_announcements, days=1)
    step("news", ingest.update_news, google_for_tracked=False)
    run_alerts()


def run_alerts():
    step("alerts", alerts.run)
    step("push", notify.push_instant)


def fundamentals():
    step("fundamentals", ingest.update_fundamentals)
    step("quarterly results", ingest.update_nse_results)
    step("shareholding + pledges", ingest.update_shareholding)
    step("metrics", metrics.compute_all)
    step("ML walk-forward training", ml.train_evaluate)
    step("forecasts", forecast.run_all)
    step("AI stock notes", llm.stock_notes)


def sync_config():
    """Mirror config/watchlist.csv and config/portfolio.csv (if present) into the DB.
    Used by GitHub Actions, where the repo files are the source of truth."""
    import pandas as pd
    from .config import ROOT
    for fname, table in (("watchlist.csv", "watchlists"), ("portfolio.csv", "portfolio")):
        path = ROOT / "config" / fname
        if not path.exists():
            continue
        df = pd.read_csv(path, comment="#").dropna(subset=["symbol"])
        df.columns = [c.strip().lower() for c in df.columns]
        df["symbol"] = df.symbol.str.strip().str.upper()
        if table == "watchlists":
            rows = [{"name": r.get("list") if isinstance(r.get("list"), str) else "Main", "symbol": r["symbol"],
                     "note": r.get("note") if isinstance(r.get("note"), str) else "",
                     "target_price": float(r["target_price"]) if pd.notna(r.get("target_price")) else None} for r in df.to_dict("records")]
        else:
            rows = [{"symbol": r["symbol"], "qty": float(r["qty"]), "avg_price": float(r["avg_price"]),
                     "buy_date": r.get("buy_date") if isinstance(r.get("buy_date"), str) else None} for r in df.to_dict("records")]
        db.execute(f"DELETE FROM {table}")
        db.upsert(table, rows)
        known = set(db.query("SELECT symbol FROM companies").symbol)
        for r in rows:
            if known and r["symbol"] not in known:
                log.warning("%s: %s is not an NSE equity symbol", fname, r["symbol"])
            db.execute("UPDATE companies SET in_universe=1 WHERE symbol=?", (r["symbol"],))
        log.info("synced %d rows from %s", len(rows), fname)


def status():
    rows = db.query("SELECT key, value FROM meta WHERE key NOT LIKE 'screen:%' ORDER BY key")
    print(rows.to_string(index=False))
    for t in ("companies", "prices_daily", "financials", "shareholding", "announcements", "news", "metrics", "alerts"):
        print(f"{t:15s} {db.query(f'SELECT COUNT(*) n FROM {t}').n.iloc[0]:>10,}")


def is_market_hours():
    now = datetime.now()  # assumes machine clock is IST
    return now.weekday() < 5 and (9, 0) <= (now.hour, now.minute) <= (16, 0)


def schedule():
    from apscheduler.schedulers.blocking import BlockingScheduler
    s = BlockingScheduler(timezone="Asia/Kolkata")

    def ann_job():
        if is_market_hours() and step("announcements", ingest.update_announcements, days=1):
            run_alerts()

    def news_job():
        if step("news", ingest.update_news, google_for_tracked=False):
            run_alerts()

    s.add_job(ann_job, "interval", minutes=2, id="ann", max_instances=1, coalesce=True)
    s.add_job(news_job, "interval", minutes=5, id="news", max_instances=1, coalesce=True)
    s.add_job(lambda: step("google news (tracked)", ingest.update_news), "interval", hours=1, id="gnews")
    s.add_job(daily, "cron", day_of_week="mon-fri", hour=18, minute=45, id="daily")
    s.add_job(fundamentals, "cron", day_of_week="sat", hour=10, id="fund")
    s.add_job(lambda: notify.digest("daily"), "cron", day_of_week="mon-fri", hour=8, minute=0, id="digest")
    s.add_job(lambda: notify.digest("weekly"), "cron", day_of_week="sat", hour=9, id="weekly")
    log.info("Scheduler running (Ctrl+C to stop). Announcements every 2 min in market hours, news every 5 min, "
             "EOD job 18:45, fundamentals Saturday, digest 08:00.")
    s.start()


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print(__doc__)
        return
    cmd, args = argv[0], argv[1:]
    db.init()
    if cmd == "setup":
        setup()
    elif cmd == "daily":
        daily()
    elif cmd == "intraday":
        intraday()
    elif cmd == "fundamentals":
        fundamentals()
    elif cmd == "compute":
        metrics.compute_all()
    elif cmd == "alerts":
        run_alerts()
    elif cmd == "digest":
        notify.digest(args[0] if args else "daily")
    elif cmd == "schedule":
        schedule()
    elif cmd == "status":
        status()
    elif cmd == "sync-config":
        sync_config()
    elif cmd == "train":
        ml.train_evaluate()
    elif cmd == "forecast":
        forecast.run_all()
    elif cmd == "ai-notes":
        llm.stock_notes()
    elif cmd == "ai-usage":
        print("model:", llm.model() if llm.enabled() else "(no OPENAI_API_KEY)", "| this month:", llm.usage(),
              "| budget left: $%.2f" % llm.budget_left())
    elif cmd == "export-site":
        from . import export_site
        export_site.export()
    elif cmd == "has-data":  # exit code 0 if the database already has computed data
        ok = db.has_data()
        print("database:", "PostgreSQL" if db.IS_PG else "SQLite", "| has data:", ok)
        sys.exit(0 if ok else 1)
    elif cmd == "watch":
        sym = args[0].upper()
        db.upsert("watchlists", [{"name": args[1] if len(args) > 1 else "Main", "symbol": sym, "note": "",
                                  "target_price": float(args[2]) if len(args) > 2 else None}])
        db.execute("UPDATE companies SET in_universe=1 WHERE symbol=?", (sym,))
        print(f"Added {sym}")
    elif cmd == "hold":
        sym = args[0].upper()
        db.upsert("portfolio", [{"symbol": sym, "qty": float(args[1]), "avg_price": float(args[2]), "buy_date": None}])
        db.execute("UPDATE companies SET in_universe=1 WHERE symbol=?", (sym,))
        print(f"Added holding {sym}")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
