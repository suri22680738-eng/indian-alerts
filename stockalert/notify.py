"""Free delivery channels (Section 5.1): Telegram Bot API, SMTP email, console. Instant push for high-priority
alerts, plus a pre-market morning digest and a weekend summary."""
import html
import json
import logging
import smtplib
from datetime import date, datetime, timedelta
from email.mime.text import MIMEText

import pandas as pd
import requests

from . import db, zones
from .config import INSTANT_PRIORITY, get

log = logging.getLogger("notify")
PRI = {"P1": 1, "P2": 2, "P3": 3}
ICON = {"P1": "🔴", "P2": "🟠", "P3": "🔵"}
DISCLAIMER = "Information only, not investment advice. Data from free public sources; may be delayed or incomplete."


def telegram(text):
    token, chat = get("TELEGRAM_BOT_TOKEN"), get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    ok = True
    for i in range(0, len(text), 3900):
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              data={"chat_id": chat, "text": text[i:i + 3900], "parse_mode": "HTML",
                                    "disable_web_page_preview": "true"}, timeout=30)
            ok &= r.status_code == 200
            if r.status_code != 200:
                log.warning("telegram: %s %s", r.status_code, r.text[:200])
        except requests.RequestException as e:
            log.warning("telegram: %s", e)
            ok = False
    return ok


def email(subject, body_html):
    host, user, pw, to = get("SMTP_HOST"), get("SMTP_USER"), get("SMTP_PASSWORD"), get("ALERT_EMAIL_TO")
    if not (host and user and pw and to):
        return False
    msg = MIMEText(body_html, "html", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    try:
        with smtplib.SMTP(host, int(get("SMTP_PORT", "587")), timeout=30) as s:
            s.starttls()
            s.login(user, pw)
            s.sendmail(user, [x.strip() for x in to.split(",")], msg.as_string())
        return True
    except Exception as e:
        log.warning("email: %s", e)
        return False


def _scores(symbol):
    if not symbol:
        return ""
    df = db.query("SELECT metric, value FROM metrics WHERE symbol=? AND metric LIKE 'score_%'", (symbol,))
    d = dict(zip(df.metric, df.value))
    keys = [("Q", "score_quality"), ("G", "score_growth"), ("V", "score_value"), ("M", "score_momentum"),
            ("S", "score_safety"), ("Gov", "score_governance"), ("All", "score_overall")]
    return " · ".join(f"{k} {d[v]:.0f}" for k, v in keys if v in d and pd.notna(d[v]))


def format_alert(a, rich=True):
    nums = json.loads(a.get("numbers") or "{}")
    nums_txt = ", ".join(f"{k}={v}" for k, v in nums.items() if v is not None)
    sc = _scores(a.get("symbol"))
    e = html.escape
    lines = [f"{ICON.get(a['priority'], '')} <b>[{a['priority']}] {e(a['title'])}</b>",
             f"<i>{e(a['category'])}</i> — {e(a.get('why') or '')}"]
    if nums_txt:
        lines.append(f"Numbers: {e(nums_txt)}")
    if sc:
        lines.append(f"Scores: {sc}")
    if a.get("rule") == "zone_change" and a.get("symbol"):
        z = _zone(a["symbol"])
        if z:  # private (Telegram/email only) buy/sell wording - never stored or published
            lines.append(e(zones.private_text(z)))
    if a.get("source"):
        lines.append(f'<a href="{e(a["source"])}">Source</a>')
    return "\n".join(lines)


def _zone(symbol):
    df = db.query("SELECT data FROM zones WHERE symbol=?", (symbol,))
    return json.loads(df.data.iloc[0]) if len(df) else None


def _tracked():
    return set(db.query("SELECT symbol FROM watchlists UNION SELECT symbol FROM portfolio").symbol)


def push_instant():
    """Send unsent alerts at/above INSTANT_PRIORITY for tracked stocks (or all, if ALERT_PUSH_SCOPE=all)."""
    al = db.query("SELECT * FROM alerts WHERE sent=0 ORDER BY id")
    if al.empty:
        return 0
    scope_all = get("ALERT_PUSH_SCOPE", "tracked").lower() == "all"
    tracked = _tracked()
    lim = PRI.get(INSTANT_PRIORITY, 1)
    sendable = al[al.priority.map(PRI) <= lim]
    if not scope_all:
        sendable = sendable[sendable.symbol.isin(tracked) | sendable.symbol.isna() | (sendable.rule == "screen_change")]
    sent_ids = []
    for a in sendable.to_dict("records"):
        txt = format_alert(a)
        ok_t = telegram(txt)
        ok_e = email(f"[{a['priority']}] {a['title']}", txt.replace("\n", "<br>") + f"<br><br><small>{DISCLAIMER}</small>")
        print(txt.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""), "\n")
        if ok_t or ok_e or not (get("TELEGRAM_BOT_TOKEN") or get("SMTP_USER")):
            sent_ids.append(a["id"])
    # everything else is marked as handled for instant purposes; it goes to the digest
    db.execute("UPDATE alerts SET sent=1 WHERE sent=0 AND id <= ?", (int(al.id.max()),))
    return len(sent_ids)


def digest(kind="daily"):
    days = 7 if kind == "weekly" else 1
    since = (datetime.now() - timedelta(days=days)).isoformat(sep=" ", timespec="seconds")
    al = db.query("SELECT * FROM alerts WHERE created_at >= ? ORDER BY priority, created_at DESC", (since,))
    tracked = _tracked()
    e = html.escape
    title = f"{'Weekend summary' if kind == 'weekly' else 'Morning digest'} — {date.today():%d %b %Y}"
    parts = [f"<b>{title}</b>"]
    mine = al[al.symbol.isin(tracked)]
    if len(mine):
        parts.append(f"\n<b>Your stocks ({len(mine)})</b>")
        parts += [f"{ICON[a.priority]} {e(a.title)}" for a in mine.head(25).itertuples()]
    p1 = al[(al.priority == "P1") & ~al.symbol.isin(tracked)]
    if len(p1):
        parts.append(f"\n<b>P1 across universe ({len(p1)})</b>")
        parts += [f"🔴 {e(a.title)}" for a in p1.head(20).itertuples()]
    scr = al[al.rule == "screen_change"]
    if len(scr):
        parts.append("\n<b>Screen changes</b>")
        parts += [f"• {e(a.title)}" for a in scr.head(15).itertuples()]
    up = db.query("""SELECT symbol, date, purpose FROM board_meetings WHERE date BETWEEN date('now') AND date('now','+7 days')
                     AND (purpose LIKE '%Result%' OR description LIKE '%Result%') AND symbol IN
                     (SELECT symbol FROM watchlists UNION SELECT symbol FROM portfolio) ORDER BY date""")
    if len(up):
        parts.append("\n<b>Upcoming results (your stocks)</b>")
        parts += [f"• {r.symbol} — {r.date}" for r in up.itertuples()]
    zq = db.query("""SELECT symbol, zone, data FROM zones WHERE symbol IN
                     (SELECT symbol FROM watchlists UNION SELECT symbol FROM portfolio) ORDER BY symbol""")
    if len(zq):  # private wording: Telegram/email only
        order = {"below": 0, "cheap_low_quality": 1, "above": 2, "within": 3}
        zq = zq.assign(o=zq.zone.map(order)).sort_values(["o", "symbol"])
        parts.append("\n<b>Your stocks — price zones</b>")
        for r in zq.itertuples(index=False):
            parts.append(f"<b>{e(r.symbol)}</b> " + e(zones.private_text(json.loads(r.data))))
    counts = al.priority.value_counts().to_dict()
    parts.append(f"\nTotal alerts: P1 {counts.get('P1', 0)} · P2 {counts.get('P2', 0)} · P3 {counts.get('P3', 0)}")
    parts.append(f"<i>{DISCLAIMER}</i>")
    text = "\n".join(parts)
    telegram(text)
    email(title, text.replace("\n", "<br>"))
    print(text)
    return text
