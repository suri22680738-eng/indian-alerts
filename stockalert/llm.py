"""OpenAI (ChatGPT API) helpers - optional; everything works without OPENAI_API_KEY.

Use: stock_notes() - weekly plain-English note per stock explaining its scores, red flags and forecast.
(Filing/news summaries were removed by choice; event classification stays rule-based and free.)
Not used to predict prices. A monthly budget cap (OPENAI_MONTHLY_BUDGET_USD, default 3) stops calls when reached.
The key lives only in .env / GitHub secrets and is never sent to the website."""
import json
import logging
import time
from datetime import date, datetime

import requests

from . import db
from .config import get

log = logging.getLogger("llm")
API = "https://api.openai.com/v1"
PREFERRED = ["gpt-5-mini", "gpt-4.1-mini", "gpt-4o-mini", "gpt-5-nano", "gpt-4.1-nano"]
DISCLAIMER_RULE = ("Be factual and neutral. Never recommend buying, selling or holding, never give target prices, "
                   "never promise returns.")


def enabled():
    return bool(get("OPENAI_API_KEY"))


def _headers():
    return {"Authorization": f"Bearer {get('OPENAI_API_KEY')}", "Content-Type": "application/json"}


_model = None


def model():
    """OPENAI_MODEL if set, otherwise the first inexpensive model this key can access."""
    global _model
    if _model:
        return _model
    if get("OPENAI_MODEL"):
        _model = get("OPENAI_MODEL")
        return _model
    try:
        r = requests.get(f"{API}/models", headers=_headers(), timeout=30)
        ids = {m["id"] for m in r.json().get("data", [])} if r.status_code == 200 else set()
    except requests.RequestException:
        ids = set()
    minis = sorted(i for i in ids if "mini" in i and not any(x in i for x in ("audio", "realtime", "tts", "transcribe", "search")))
    _model = next((m for m in PREFERRED if m in ids), minis[0] if minis else PREFERRED[0])
    log.info("OpenAI model: %s", _model)
    return _model


# ---------------------------------------------------------------- budget
def _usage_key():
    return f"openai_usage:{date.today():%Y-%m}"


def usage():
    return json.loads(db.get_meta(_usage_key()) or '{"in": 0, "out": 0, "usd": 0, "calls": 0}')


def budget_left():
    return float(get("OPENAI_MONTHLY_BUDGET_USD", "3")) - usage()["usd"]


def _record(inp, out):
    u = usage()
    # USD per 1M tokens; defaults are on the high side of small models (gpt-5-mini lists ~0.25 in / 2.00 out)
    price_in, price_out = float(get("OPENAI_PRICE_IN", "0.40")), float(get("OPENAI_PRICE_OUT", "2.00"))
    u["in"] += inp
    u["out"] += out
    u["calls"] += 1
    u["usd"] = round(u["in"] / 1e6 * price_in + u["out"] / 1e6 * price_out, 4)
    db.set_meta(_usage_key(), json.dumps(u))


def chat_json(system, user, max_tokens=1500):
    """One chat call returning parsed JSON, or None (no key, over budget, or API error)."""
    if not enabled():
        return None
    if budget_left() <= 0:
        log.warning("OpenAI monthly budget reached - skipping")
        return None
    body = {"model": model(), "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"}, "max_completion_tokens": max_tokens}
    if body["model"].startswith(("gpt-5", "o")):
        body["reasoning_effort"] = "low"
    for attempt in range(3):
        try:
            r = requests.post(f"{API}/chat/completions", headers=_headers(), json=body, timeout=120)
        except requests.RequestException as e:
            log.warning("OpenAI request failed: %s", e)
            time.sleep(3 * (attempt + 1))
            continue
        if r.status_code == 400 and "reasoning_effort" in body and "reasoning" in r.text:
            body.pop("reasoning_effort")
            continue
        if r.status_code in (429, 500, 502, 503):
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code != 200:
            log.warning("OpenAI error %s: %s", r.status_code, r.text[:300])
            return None
        js = r.json()
        u = js.get("usage", {})
        _record(u.get("prompt_tokens", 0), u.get("completion_tokens", 0))
        try:
            return json.loads(js["choices"][0]["message"]["content"])
        except (KeyError, ValueError, TypeError):
            return None
    return None


# ---------------------------------------------------------------- per-stock notes
NOTE_SYSTEM = (
    "You write short notes for a personal stock-research dashboard about Indian listed companies. For each company in "
    "the input JSON, explain in plain English (3-4 sentences, max 90 words) what its scores, key ratios, red flags and "
    "statistical forecast say, and give 1-2 concrete things to watch. Mention uncertainty where the forecast model is "
    "not validated. Return JSON {\"notes\": [{\"symbol\": ..., \"note\": ..., \"watch\": ...}]}. " + DISCLAIMER_RULE)

NOTE_FIELDS = ["price", "mcap_cr", "pe", "pe_5y_median", "pb", "roe_pct", "roce_pct", "debt_equity", "rev_cagr_3y_pct",
               "profit_cagr_3y_pct", "rev_yoy_q_pct", "pat_yoy_q_pct", "cfo_pat", "piotroski", "altman_z_em", "pledge_pct",
               "promoter_pct", "ret_12m", "score_quality", "score_growth", "score_value", "score_momentum", "score_safety",
               "score_governance", "score_overall"]


def stock_notes(symbols=None, batch=5, max_age_days=6):
    if not enabled():
        return 0
    from . import metrics
    W = metrics.load_wide()
    have = db.query("SELECT symbol, generated_at FROM ai_notes")
    cutoff = (datetime.now().date().toordinal() - max_age_days)
    fresh = {s for s, g in zip(have.symbol, have.generated_at) if g and date.fromisoformat(g[:10]).toordinal() > cutoff}
    syms = [s for s in (symbols or list(W.index)) if s in W.index and s not in fresh]
    fc = db.query("SELECT symbol, horizon, data FROM forecasts")
    fc_by = {}
    for r in fc.itertuples(index=False):
        d = json.loads(r.data)
        fc_by.setdefault(r.symbol, {})[r.horizon] = {"expected_return_pct": d["expected_return_pct"], "p_gain": round(d["mc"]["p_gain"], 2),
                                                     "range_p10_p90": [round(d["mc"]["p10"], 1), round(d["mc"]["p90"], 1)],
                                                     "method": d["method"], "model_validated": d["model"]["validated"]}
    ev = db.query("""SELECT symbol, COALESCE(ai_summary, category) AS s FROM announcements WHERE dt >= date('now','-30 days')
                     AND event_type != 'other' ORDER BY dt DESC""")
    ev_by = ev.groupby("symbol").s.apply(lambda x: list(x)[:4]).to_dict() if len(ev) else {}
    done = 0
    for i in range(0, len(syms), batch):
        chunk = syms[i:i + batch]
        payload = []
        for s in chunk:
            m = W.loc[s]
            payload.append({"symbol": s, "name": m.get("name"), "industry": m.get("industry"),
                            "metrics": {k: (round(float(m[k]), 2) if k in m and m[k] == m[k] else None) for k in NOTE_FIELDS},
                            "red_flags": metrics.red_flags(m.to_dict()), "forecast": fc_by.get(s, {}),
                            "recent_filings": ev_by.get(s, [])})
        res = chat_json(NOTE_SYSTEM, json.dumps(payload, ensure_ascii=False, default=str), max_tokens=2000)
        if not res:
            break
        as_text = lambda v: "; ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v or "")  # noqa: E731
        rows = [{"symbol": n.get("symbol"), "note": as_text(n.get("note"))[:900], "watch": as_text(n.get("watch"))[:400],
                 "generated_at": datetime.now().isoformat(timespec="minutes"), "model": model()}
                for n in res.get("notes", []) if isinstance(n, dict) and n.get("symbol") in chunk]
        db.upsert("ai_notes", rows)
        done += len(rows)
    log.info("AI stock notes: %d written (budget left $%.2f)", done, budget_left())
    return done
