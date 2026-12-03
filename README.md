# Indian Stock Intelligence & Alert Platform

A personal research and alert tool for NSE-listed stocks. It is built entirely on **free data sources**
and runs either on your PC or on **GitHub Actions** (free scheduled scraping, with alerts sent to
Telegram or email).

It reads exchange filings, financial statements, shareholding, insider trades and news. From these it
computes 100+ fundamental metrics and sector-relative scores, and sends explainable alerts when something
important changes.

> **Disclaimer:** information only, not investment advice. Data comes from free public sources and may be
> delayed, incomplete or mis-parsed. Always verify against the source filing. This tool does not issue
> buy/sell recommendations. Doing that for others in India requires SEBI registration.

## What it does

| Area | Details |
|---|---|
| **Fundamentals** | Valuation (P/E, P/B, EV/EBITDA, PEG, FCF yield, 5-yr P/E band, Graham number, DCF, reverse DCF); profitability (ROE, ROCE, ROIC, margins, DuPont); growth (YoY, 3-yr CAGR, consistency, quarterly YoY/QoQ); health (D/E, net debt/EBITDA, interest cover, Altman Z-EM); cash-flow quality (CFO/PAT, accruals); working capital (debtor/inventory/payable days, CCC); ownership (promoter %, pledge, insider net buying, dilution); market (returns, RS vs Nifty, DMAs, 52-week range, volatility, beta, delivery %); bank NPA/CAR |
| **Models** | Piotroski F-score, Altman Z (emerging-market), Beneish M-score, Greenblatt Magic Formula rank, Graham defensive criteria |
| **Scores (0–100)** | Quality, Growth, Value, Momentum, Safety, Governance, News sentiment: percentiles vs industry peers, blended with investor profiles (balanced / quality / value / growth / momentum) |
| **Red-flag detector** | Profit up but cash flow down, stretching debtor/inventory days, pledge > 20% or rising, auditor exit, frequent dilution, rating downgrades, ASM/GSM, regulatory action, Beneish > −1.78, distress Z |
| **Alerts (35 rules)** | Results and earnings surprise, margin change, upcoming results, quality improving, cash-flow divergence, leverage, working-capital stress, distress, under/over-valuation, fair-value gap, saved-screen entry/exit, promoter and pledge changes, insider buying clusters, bulk/block deals, auditor/KMP exits, regulatory action, dilution, credit ratings, corporate actions, M&A, large orders, capex, disruptions, litigation, negative news spikes, positive catalysts, price/volume/technical levels, surveillance, portfolio concentration, thesis broken. All thresholds are editable in [`config/alert_rules.json`](config/alert_rules.json) |
| **News & filings NLP** | Entity linking to NSE symbols, rule-based event classification, VADER sentiment with a finance lexicon, materiality (amount vs revenue), de-duplication across outlets |
| **App (Streamlit)** | Dashboard with sector heatmap, stock page (chart, scores, ratios vs peers, 5-yr financials, shareholding, pledges, insider trades, news, filings, valuation band, peers), formula screener with presets, Excel export and saved-screen alerts, watchlists, portfolio (P&L, XIRR, allocation), alerts centre (filters, outcome tracking, threshold editor, mutes), compare, calendar, glossary, data health |
| **Delivery** | Telegram bot, email (SMTP), in-app feed, morning digest, weekend summary |

## Free data sources

| Data | Source |
|---|---|
| Company master, Nifty 500 & industries | NSE archives (`EQUITY_L.csv`, `ind_nifty500list.csv`) |
| Prices (adjusted, 5 yrs) | Yahoo Finance via `yfinance` |
| Delivery % | NSE daily bhavcopy |
| Annual & quarterly statements | Yahoo Finance (consolidated, auto-converted to INR) |
| Quarterly results | NSE XBRL results comparison API |
| Announcements, shareholding, pledges, insider (PIT), SAST, bulk/block deals, corporate actions, board meetings, credit ratings, ASM/GSM | NSE public JSON APIs |
| News | RSS: Economic Times, Mint, Business Standard, Business Line, RBI, Google News |

NSE endpoints are scraped politely (throttled). They are suitable for personal use. NSE's terms restrict
commercial reuse and redistribution, so **the scraped database is never committed to this repo**.

## Forecasts, price zones and AI notes

- **Forecasts (30 / 90 days):** GARCH volatility plus 10,000 bootstrapped Monte Carlo paths give a price
  *distribution*: median, 10th–90th percentile range, probability of a gain, VaR/CVaR and bull/base/bear cases.
  ML models (Ridge, Random Forest, LightGBM) are re-tested walk-forward every week. One is used only if it beats
  the "matches Nifty" baseline out of sample (rank IC > 0.02, t > 2); the Models page shows the results.
- **Price zones:** fair-value ranges (P/E band, P/B band, peer EV/EBITDA, DCF) combined with a 15% margin of
  safety, quality and red-flag checks, and the stock's own P/E history:
  - *below* value range (quality OK), *below but quality concerns*, *within*, or *above*;
  - the public site uses this neutral wording only;
  - your **private Telegram** gets accumulate/trim levels for your watchlist stocks: an instant alert when a
    stock changes zone, and a zones section in the morning digest.

  Showing buy/sell calls to the public would need SEBI Research Analyst registration.
- **AI notes:** a weekly plain-English note per stock via the OpenAI API (`OPENAI_API_KEY`), with a monthly
  budget cap (`OPENAI_MONTHLY_BUDGET_USD`).

## Run locally

```bash
pip install -r requirements.txt
cp .env.example .env                 # optional: Telegram / email settings
python -m stockalert.cli setup       # first run: downloads 5 yrs of data (~30-60 min for Nifty 500)
streamlit run app.py                 # open http://localhost:8501
```

Keep data fresh with `python -m stockalert.cli daily` after market close, or leave
`python -m stockalert.cli schedule` running. It polls announcements every 2 minutes in market hours and
news every 5 minutes, runs the EOD job at 18:45 IST, refreshes fundamentals on Saturdays and sends the
digest at 08:00.

Other commands: `intraday`, `fundamentals`, `compute`, `alerts`, `digest [weekly]`, `status`,
`watch SYMBOL [LIST] [TARGET]`, `hold SYMBOL QTY AVG_PRICE`, `sync-config`.

Set `UNIVERSE` in `.env` to `nifty500` (default), `all` (every NSE stock, slow) or `watchlist`.

## Run on GitHub Actions (daily scraping)

The workflow [`.github/workflows/scrape.yml`](.github/workflows/scrape.yml) runs on this schedule:

| When (IST) | Job |
|---|---|
| Mon–Fri 18:45 | `daily`: prices, delivery, filings, ownership, news, metrics, alerts |
| Mon–Fri hourly 09:30–15:30 | `intraday`: announcements + news + alerts |
| Mon–Fri 08:00 | `digest`: morning summary |
| Saturday 10:00 | `fundamentals`: statements, results, shareholding + weekend summary |

The first run finds no database and runs `setup` automatically. You can also start any job manually
under **Actions → Stock data & alerts → Run workflow**.

The SQLite database is kept between runs in the **GitHub Actions cache**, which only the workflow can
use. It is not published as a download, so scraped NSE data is not redistributed.

**Setup** (Settings → Secrets and variables → Actions):

| Secret | Purpose |
|---|---|
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Telegram alerts (create a bot with @BotFather) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `ALERT_EMAIL_TO` | Email alerts (Gmail: `smtp.gmail.com`, `587`, App Password) |
| `PORTFOLIO_CSV` | Your holdings, kept private. Paste CSV text: `symbol,qty,avg_price,buy_date` + one line per holding |

Optional **variables**: `UNIVERSE`, `INSTANT_PRIORITY` (`P1`/`P2`/`P3`), `ALERT_PUSH_SCOPE`
(`tracked` = only watchlist/portfolio stocks are pushed instantly, `all` = everything).

Edit [`config/watchlist.csv`](config/watchlist.csv) to choose the stocks you track. This file is public
in a public repo.

The free tier gives public repos unlimited Actions minutes. Two caveats: NSE sometimes blocks cloud IP
addresses, and steps that fail are logged and skipped without stopping the run. Check the run log and
`status` output.

## Project layout

```
app.py                      Streamlit UI
stockalert/
  sources/nse.py            NSE APIs + archives
  sources/yahoo.py          yfinance prices & statements
  sources/news.py           RSS feeds
  ingest.py                 ingestion jobs -> SQLite (point-in-time, versioned financials)
  nlp.py                    entity linking, event classification, sentiment, materiality
  metrics.py                fundamentals catalog, models, red flags, scores
  screener.py               formula screener + presets + saved screens
  alerts.py                 alert rules, de-duplication, outcome tracking
  notify.py                 Telegram / email / digests
  cli.py                    commands + scheduler
config/alert_rules.json     alert thresholds & priorities
config/watchlist.csv        stocks you track
.github/workflows/scrape.yml  scheduled scraping
```

## Known limitations of free data

- Yahoo provides about 4–5 years of annual and 5 quarters of quarterly statements, not 10+ years.
- Not available for free: FII/DII/MF holding splits, related-party transactions, contingent liabilities,
  concall transcripts, consensus estimates. The rules that need them are omitted.
- Event classification is rule-based (keywords). It is explainable but can misfire, so check the source.
- NSE quarterly XBRL results may be standalone, while Yahoo figures are consolidated.
