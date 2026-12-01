"""Free, local NLP for announcements and news (blueprint Section 6):
entity linking -> event classification -> sentiment -> materiality -> clustering.
VADER (free) is extended with a finance lexicon; event types are rule-based and explainable."""
import re
from functools import lru_cache

from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

from . import db

FIN_LEXICON = {
    "beat": 2.0, "beats": 2.0, "surge": 2.5, "surges": 2.5, "soars": 2.5, "jumps": 2.0, "rallies": 2.0,
    "upgrade": 2.0, "upgraded": 2.0, "outperform": 2.0, "record": 1.5, "bags": 1.5, "wins": 1.8,
    "order": 0.8, "orders": 0.8, "approval": 1.5, "approves": 1.2, "expansion": 1.2, "profit": 1.0,
    "dividend": 1.0, "bonus": 1.2, "buyback": 1.5, "acquire": 0.8, "pli": 1.2, "growth": 1.2,
    "miss": -2.0, "misses": -2.0, "plunge": -2.8, "plunges": -2.8, "slumps": -2.5, "tanks": -2.8,
    "crash": -3.0, "falls": -1.5, "declines": -1.5, "drops": -1.5, "downgrade": -2.5, "downgraded": -2.5,
    "loss": -1.8, "losses": -1.8, "default": -3.0, "fraud": -3.5, "raid": -2.8, "searches": -2.0,
    "penalty": -2.2, "fine": -1.5, "resigns": -2.0, "resignation": -2.0, "probe": -2.2, "sebi": -0.5,
    "pledge": -1.5, "pledged": -1.5, "litigation": -1.8, "lawsuit": -2.0, "warning": -2.0,
    "fire": -2.5, "strike": -2.0, "shutdown": -2.5, "recall": -2.2, "insolvency": -3.0, "nclt": -2.0,
    "weak": -1.5, "slowdown": -1.5, "cut": -1.2, "qualified": -1.5, "forensic": -2.5, "delay": -1.2,
}

_analyzer = SentimentIntensityAnalyzer()
_analyzer.lexicon.update(FIN_LEXICON)

# (event_type, alert_rule, regex) - first match wins, ordered by severity
EVENT_RULES = [
    ("regulatory", "regulatory_action",
     r"\bsebi\b.*\b(order|penalt|ban|show cause|bars?|restrain)|forensic audit|\b(ed|income tax|it|gst|cbi|dri)\b (raid|search|survey)|"
     r"\braid(s|ed)?\b|search (and|&) seizure|show cause notice|enforcement directorate|insolvency|\bcirp\b|"
     r"\bnclt\b.{0,60}\b(admit|insolvency|petition (filed )?against|liquidation)"),  # NCLT also approves mergers -> not regulatory
    ("governance_exit", "governance_exit",
     r"(resign|resignation|cessation|steps? down|quits?)\b.*\b(auditor|cfo|ceo|chief financial|chief executive|managing director|"
     r"company secretary|independent director|statutory auditor)|(auditor|cfo|ceo|chief financial officer|company secretary|"
     r"independent director|managing director).*\b(resign|resignation|cessation|steps? down|quits?)"),
    ("rating", "rating_change", r"credit rating|\brating\b.*(upgrade|downgrade|revis|reaffirm|watch)|crisil|icra|care ratings|india ratings"),
    ("mna", "mna", r"\b(acquisition|acquire[sd]?|merger|amalgamation|demerger|scheme of arrangement|delisting|open offer|takeover|stake sale|divest)"),
    ("disruption", "disruption",
     r"\b(fire|explosion|blast|flood|accident)\b.{0,60}\b(plant|factory|unit|facility|refinery|warehouse|mine|site|works)\b|"
     r"\b(plant|factory|unit|facility|refinery|warehouse|mine)\b.{0,60}\b(fire|explosion|blast|flood|shut|halt)|"
     r"\b(strike|lock ?out)\b.{0,40}\b(workers|employees|union|plant|factory)\b|\b(workers|employees|union)\b.{0,40}\b(strike|lock ?out)\b|"
     r"\b(plant closure|production halt|halts? production|suspension of operations|suspends? operations|product recall|recalls?)\b"),
    ("litigation", "litigation", r"\b(litigation|lawsuit|arbitration|court|tribunal|penalty|fine of|demand notice|tax demand|claim against)\b"),
    ("dilution", "dilution", r"\b(preferential (issue|allotment)|\bqip\b|qualified institutions placement|warrants?|rights issue|fund ?rais|esop|allotment of equity)"),
    ("order_win", "order_win", r"\b(order|contract|letter of award|loa|work order|bags|wins|secures|purchase order)\b"),
    ("capex", "capex_plan", r"\b(capex|capacity expansion|new plant|greenfield|brownfield|commission(ed|ing)|expansion plan|capital expenditure)\b"),
    ("positive_catalyst", "positive_catalyst", r"\b(usfda approval|anda approval|\bpli\b|production linked|approval from|patent granted|launch(es|ed)?|tie-?up|partnership|mou)\b"),
    ("corporate_action", "corporate_action", r"\b(dividend|bonus|stock split|sub-?division|buy ?back|record date)\b"),
    ("results", "results_filed", r"\b(financial results|quarterly results|q[1-4] (results|earnings|profit)|net profit|results for the (quarter|period)|earnings)\b"),
]
_COMPILED = [(t, rule, re.compile(p, re.I)) for t, rule, p in EVENT_RULES]

# Announcement categories from NSE ('desc' field) that are routine noise
ROUTINE = re.compile(r"trading window|loss of share|duplicate share|newspaper publication|certificate under|"
                     r"compliance certificate|copy of newspaper|book closure|investor (meet|presentation)|analysts?/institutional|"
                     r"updates?$|general updates|shareholders meeting|record date|esop|clarification", re.I)

BASE_MATERIALITY = {"regulatory": 0.9, "governance_exit": 0.8, "rating": 0.7, "mna": 0.8, "disruption": 0.7,
                    "litigation": 0.5, "dilution": 0.6, "order_win": 0.4, "capex": 0.4, "positive_catalyst": 0.4,
                    "corporate_action": 0.3, "results": 0.6, "other": 0.1}


def sentiment(text):
    return round(_analyzer.polarity_scores(text or "")["compound"], 3)


def classify(text, category=""):
    """Returns (event_type, alert_rule). NSE category (e.g. 'Credit Rating- Revision') is checked first."""
    cat = category or ""
    joined = f"{cat}. {text or ''}"
    if re.search(r"credit rating", cat, re.I):
        return "rating", "rating_change"
    if re.search(r"financial result|outcome of board meeting", cat, re.I) and re.search(r"result", joined, re.I):
        return "results", "results_filed"
    if re.search(r"resignation|cessation|change in (director|auditor|kmp|management)", cat, re.I):
        if re.search(r"auditor|cfo|chief financial|ceo|chief executive|managing director|company secretary|independent director", joined, re.I) \
                and re.search(r"resign|cessation|steps? down", joined, re.I):
            return "governance_exit", "governance_exit"
    if ROUTINE.search(cat) and not re.search(r"sebi|raid|search|forensic", joined, re.I):
        return "other", None
    for etype, rule, rx in _COMPILED:
        if rx.search(joined):
            return etype, rule
    return "other", None


AMOUNT = re.compile(r"(?:rs\.?|inr|₹)\s*([\d,]+(?:\.\d+)?)\s*(crore|cr\.?|lakh|lakhs|million|mn|billion|bn)", re.I)
UNIT = {"crore": 1e7, "cr": 1e7, "cr.": 1e7, "lakh": 1e5, "lakhs": 1e5, "million": 1e6, "mn": 1e6, "billion": 1e9, "bn": 1e9}


def amount_rs(text):
    """Largest rupee amount mentioned in text, in Rs (None if none)."""
    best = None
    for m in AMOUNT.finditer(text or ""):
        v = float(m.group(1).replace(",", "")) * UNIT[m.group(2).lower()]
        best = max(best or 0, v)
    return best


def materiality(event_type, text, ttm_revenue=None, market_cap=None):
    """0..1 - size of impact relative to the company."""
    base = BASE_MATERIALITY.get(event_type, 0.1)
    amt = amount_rs(text)
    if amt and (ttm_revenue or market_cap):
        denom = ttm_revenue or market_cap
        rel = amt / denom
        return round(min(1.0, max(base * 0.5, rel * 5)), 3), amt
    return base, amt


# ---------- entity linking ----------
STOP = re.compile(r"\b(limited|ltd\.?|ltd|india|industries|corporation|corp\.?|company|co\.?|the|and|&|enterprises|"
                  r"holdings?|services|of|private|pvt)\b", re.I)
AMBIGUOUS = {"bank", "steel", "power", "finance", "motors", "cement", "energy", "life", "insurance", "capital",
             "infra", "gas", "oil", "tech", "global", "international", "national", "general", "united", "new", "star"}


@lru_cache(maxsize=1)
def _aliases():
    df = db.query("SELECT symbol, name FROM companies WHERE in_universe=1")
    out = []
    for sym, name in df.itertuples(index=False):
        name = name or ""
        full = re.sub(r"\s+(limited|ltd\.?)$", "", name.strip(), flags=re.I).strip()
        short = re.sub(r"\s+", " ", STOP.sub(" ", name)).strip()
        cands = {full}
        if len(short) >= 4 and short.lower() not in AMBIGUOUS and len(short.split()) >= 1:
            cands.add(short)
        for a in cands:
            if len(a) >= 3:
                out.append((a, sym, re.compile(r"\b" + re.escape(a) + r"\b", re.I)))
        if len(sym) >= 3 and sym.isalpha():  # ticker in caps, case-sensitive
            out.append((sym, sym, re.compile(r"\b" + re.escape(sym) + r"\b")))
    out.sort(key=lambda x: -len(x[0]))  # longest alias first
    return out


def link_entities(text):
    """Return list of symbols mentioned in text (longest-match, non-overlapping)."""
    if not text:
        return []
    found, taken = [], []
    for alias, sym, rx in _aliases():
        for m in rx.finditer(text):
            span = m.span()
            if any(s < span[1] and span[0] < e for s, e in taken):
                continue
            taken.append(span)
            if sym not in found:
                found.append(sym)
    return found


def cluster_key(symbol, event_type, title, published):
    """Same symbol + same event type + same day => one event (de-dup across outlets)."""
    return f"{symbol}|{event_type}|{(published or '')[:10]}"
