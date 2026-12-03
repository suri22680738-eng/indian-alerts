"""Price zones: where today's price sits versus the stock's estimated value range.

Zones (stored neutrally; buy/sell wording is added ONLY in private Telegram messages - a public page must not
tell the public what to buy or sell without SEBI registration):
  below  - price under the LOWER value level: value range minus a margin of safety, AND quality / red-flag
           checks pass  (private wording: "accumulate zone")
  cheap_low_quality - price under the lower level but quality / red-flag checks fail (a possible value trap)
  within - inside the value range
  above  - price over the UPPER value level, or P/E above its own 5-year 90th percentile
           (private wording: "trim zone")

Inputs (all already computed): fair-value ranges from P/E band, P/B band, peer EV/EBITDA and DCF; own P/E history;
quality & governance scores; red flags; 200-DMA / 52-week levels; Monte Carlo 30-day range; volatility."""
import json
import logging
from datetime import date

import numpy as np

from . import db

log = logging.getLogger("zones")
MARGIN_OF_SAFETY = 0.15    # lower level = 15% below the middle of the value range (or the range's low, if lower)
MIN_QUALITY = 55           # quality score needed for the "below" (accumulate) zone
SERIOUS_FLAGS = ("Auditor resignation", "Regulatory action", "Altman Z", "Beneish", "Promoter pledge", "Credit rating downgrade",
                 "ASM/GSM")

LABELS_PUBLIC = {"below": "Below value range", "within": "Within value range", "above": "Above value range",
                 "cheap_low_quality": "Below value range — quality concerns"}
LABELS_PRIVATE = {"below": "🟢 ACCUMULATE zone", "within": "⚪ HOLD / fair zone", "above": "🔴 TRIM zone",
                  "cheap_low_quality": "🟡 Cheap but risky (possible value trap)"}


def _ordinal(x):
    n = int(round(x))
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def compute(m, price, valuation, mc30, red_flags):
    """m: metrics dict for the stock. valuation: {method: [low, mid, high, note]}. Returns dict or None."""
    if not price or not valuation:
        return None
    lows = np.array([v[0] for v in valuation.values()], dtype=float)
    mids = np.array([v[1] for v in valuation.values()], dtype=float)
    highs = np.array([v[2] for v in valuation.values()], dtype=float)
    v_low, v_mid, v_high = float(np.median(lows)), float(np.median(mids)), float(np.median(highs))
    lower = min(v_low, v_mid * (1 - MARGIN_OF_SAFETY))
    upper = v_high
    pe, p90 = m.get("pe"), m.get("pe_5y_p90")
    dispersion = float((mids.max() - mids.min()) / v_mid) if v_mid else 9
    n = len(valuation)
    confidence = "high" if n >= 3 and dispersion < 0.4 else ("medium" if n >= 2 and dispersion < 0.8 else "low")

    q = m.get("score_quality")
    serious = [f for f in red_flags if any(s.lower() in f.lower() for s in SERIOUS_FLAGS)]
    quality_ok = (q is None or q != q or q >= MIN_QUALITY) and not serious

    pe_stretched = bool(pe and p90 and pe == pe and p90 == p90 and pe > p90)
    if price <= lower:
        zone = "below" if quality_ok else "cheap_low_quality"
    elif price >= upper or pe_stretched:
        zone = "above"
    else:
        zone = "within"

    reasons = []
    gap = (price / v_mid - 1) * 100
    reasons.append(f"Price is {abs(gap):.0f}% {'below' if gap < 0 else 'above'} the middle of the value range "
                   f"(₹{v_low:,.0f}–₹{v_high:,.0f}, {n} method{'s' if n > 1 else ''})")
    if m.get("pe_percentile_hist") == m.get("pe_percentile_hist") and m.get("pe_percentile_hist") is not None:
        reasons.append(f"P/E {pe:.1f} is at the {_ordinal(m['pe_percentile_hist'])} percentile of its own 5-year history"
                       + (" — above its usual 90th percentile" if pe_stretched else "") if pe else "")
    if q is not None and q == q:
        reasons.append(f"Quality score {q:.0f}/100 " + ("(passes)" if q >= MIN_QUALITY else f"(below {MIN_QUALITY})"))
    if serious:
        reasons.append("Serious red flags: " + "; ".join(serious[:3]))
    elif red_flags:
        reasons.append(f"{len(red_flags)} minor red flag(s)")
    else:
        reasons.append("No red flags")
    dma200 = m.get("dma200")
    if dma200 and dma200 == dma200:
        reasons.append(f"Price is {'above' if price > dma200 else 'below'} its 200-day average (₹{dma200:,.0f}) — "
                       f"{'uptrend' if price > dma200 else 'downtrend'}")
    if mc30:
        reasons.append(f"Typical 30-day range from simulation: ₹{mc30['p10']:,.0f}–₹{mc30['p90']:,.0f}")
    reasons = [r for r in reasons if r]

    return {
        "price": round(price, 2), "zone": zone, "label": LABELS_PUBLIC[zone],
        "lower_level": round(lower, 2), "upper_level": round(upper, 2),
        "value_low": round(v_low, 2), "value_mid": round(v_mid, 2), "value_high": round(v_high, 2),
        "distance_to_lower_pct": round((lower / price - 1) * 100, 1), "distance_to_upper_pct": round((upper / price - 1) * 100, 1),
        "support_52w": m.get("low_52w"), "resistance_52w": m.get("high_52w"), "dma200": dma200,
        "quality_ok": bool(quality_ok), "pe_stretched": pe_stretched, "confidence": confidence,
        "methods": n, "dispersion": round(dispersion, 2), "reasons": reasons,
        "margin_of_safety_pct": MARGIN_OF_SAFETY * 100,
    }


def save(rows):
    """rows: {symbol: zone dict}. Keeps the previous zone so changes can be alerted."""
    today = date.today().isoformat()
    prev = db.query("SELECT symbol, zone, prev_zone, changed_on FROM zones")
    prev_by = {r.symbol: r for r in prev.itertuples(index=False)}
    out = []
    for sym, z in rows.items():
        p = prev_by.get(sym)
        if p is None:
            prev_zone, changed = None, None              # first computation = baseline, no alert
        elif p.zone != z["zone"]:
            prev_zone, changed = p.zone, today
        else:
            prev_zone, changed = p.prev_zone, p.changed_on
        out.append({"symbol": sym, "as_of": today, "zone": z["zone"], "prev_zone": prev_zone, "changed_on": changed,
                    "data": json.dumps(z, default=float)})
    db.upsert("zones", out)
    code = {"below": -1, "cheap_low_quality": -0.5, "within": 0, "above": 1}
    db.upsert("metrics", [{"symbol": s, "metric": "zone_code", "value": code[z["zone"]], "as_of": today} for s, z in rows.items()])
    log.info("zones: %d stocks (%s)", len(out), {k: sum(1 for z in rows.values() if z["zone"] == k) for k in code})


def private_text(z):
    """Telegram-only wording (personal use)."""
    return (f"{LABELS_PRIVATE[z['zone']]} · price ₹{z['price']:,.0f}\n"
            f"Accumulate below ₹{z['lower_level']:,.0f} ({z['distance_to_lower_pct']:+.0f}%) · "
            f"Trim above ₹{z['upper_level']:,.0f} ({z['distance_to_upper_pct']:+.0f}%) · confidence {z['confidence']}")
