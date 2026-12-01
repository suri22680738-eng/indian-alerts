"""Free news via RSS: Economic Times, Mint, Business Standard, Business Line, RBI, plus Google News
RSS per company (used for watchlist/portfolio names)."""
import hashlib
import time
from datetime import datetime
from urllib.parse import quote_plus

import feedparser
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

FEEDS = {
    "ET Markets": "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms",
    "ET Stocks News": "https://economictimes.indiatimes.com/markets/stocks/news/rssfeeds/2146842.cms",
    "ET Companies": "https://economictimes.indiatimes.com/news/company/rssfeeds/2143429.cms",
    "Mint Markets": "https://www.livemint.com/rss/markets",
    "Mint Companies": "https://www.livemint.com/rss/companies",
    "Business Standard Markets": "https://www.business-standard.com/rss/markets-106.rss",
    "Business Standard Companies": "https://www.business-standard.com/rss/companies-101.rss",
    "Business Line Markets": "https://www.thehindubusinessline.com/markets/feeder/default.rss",
    "Business Line Companies": "https://www.thehindubusinessline.com/companies/feeder/default.rss",
    "RBI Press Releases": "https://www.rbi.org.in/pressreleases_rss.xml",
}


def _parse(url, source):
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
        if r.status_code != 200:
            return []
        feed = feedparser.parse(r.content)
    except Exception:
        return []
    out = []
    for e in feed.entries:
        title = (e.get("title") or "").strip()
        link = e.get("link") or ""
        if not title:
            continue
        pub = e.get("published_parsed") or e.get("updated_parsed")
        published = datetime(*pub[:6]).isoformat(sep=" ") if pub else datetime.now().isoformat(sep=" ", timespec="seconds")
        summary = e.get("summary") or ""
        out.append({"id": hashlib.md5((link or title).encode()).hexdigest(), "title": title, "link": link,
                    "source": source, "published": published, "summary": summary[:1000]})
    return out


def fetch_feeds():
    items = []
    for source, url in FEEDS.items():
        items += _parse(url, source)
        time.sleep(0.5)
    return items


def google_news(query, source_label=None):
    url = f"https://news.google.com/rss/search?q={quote_plus(query)}+when:7d&hl=en-IN&gl=IN&ceid=IN:en"
    return _parse(url, source_label or "Google News")
