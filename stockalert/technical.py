"""Technical indicators (Quant blueprint Section 3). Used as model features and shown for context -
never as stand-alone buy/sell signals."""
import numpy as np
import pandas as pd


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / down.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def true_range(h, l, c):
    pc = c.shift()
    return pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)


def adx(h, l, c, n=14):
    up, dn = h.diff(), -l.diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    atr_ = true_range(h, l, c).ewm(alpha=1 / n, adjust=False).mean()
    pdi = 100 * pd.Series(plus_dm, index=c.index).ewm(alpha=1 / n, adjust=False).mean() / atr_
    mdi = 100 * pd.Series(minus_dm, index=c.index).ewm(alpha=1 / n, adjust=False).mean() / atr_
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def indicators(px):
    """px: DataFrame indexed by date with open/high/low/close/volume. Returns a DataFrame of indicators."""
    c = px["close"].astype(float)
    h = px["high"].astype(float).fillna(c)
    l = px["low"].astype(float).fillna(c)
    v = px["volume"].astype(float).fillna(0)
    out = pd.DataFrame(index=px.index)
    out["rsi14"] = rsi(c)
    macd = ema(c, 12) - ema(c, 26)
    sig = ema(macd, 9)
    out["macd_hist_pct"] = (macd - sig) / c * 100            # scale-free
    out["macd_pct"] = macd / c * 100
    sma20, sd20 = c.rolling(20).mean(), c.rolling(20).std()
    out["bb_pctb"] = (c - (sma20 - 2 * sd20)) / (4 * sd20)    # 0 = lower band, 1 = upper band
    out["bb_width_pct"] = 4 * sd20 / sma20 * 100
    ll, hh = l.rolling(14).min(), h.rolling(14).max()
    out["stoch_k"] = 100 * (c - ll) / (hh - ll).replace(0, np.nan)
    out["atr_pct"] = true_range(h, l, c).ewm(alpha=1 / 14, adjust=False).mean() / c * 100
    out["adx14"] = adx(h, l, c)
    obv = (np.sign(c.diff()).fillna(0) * v).cumsum()
    out["obv_slope"] = (obv - obv.shift(20)) / v.rolling(20).mean().replace(0, np.nan) / 20  # 20d OBV change in ADV units
    for n in (5, 21, 63, 126, 252):
        out[f"roc_{n}"] = (c / c.shift(n) - 1) * 100
    out["ema20_gap"] = (c / ema(c, 20) - 1) * 100
    out["sma50_gap"] = (c / c.rolling(50).mean() - 1) * 100
    out["sma200_gap"] = (c / c.rolling(200).mean() - 1) * 100
    out["dist_52wh"] = (c / c.rolling(252, min_periods=60).max() - 1) * 100
    lr = np.log(c).diff()
    out["vol_21"] = lr.rolling(21).std() * np.sqrt(252) * 100
    out["vol_63"] = lr.rolling(63).std() * np.sqrt(252) * 100
    out["vol_ratio"] = v / v.rolling(20).mean().replace(0, np.nan)
    tp = (h + l + c) / 3
    out["vwap20_gap"] = (c / ((tp * v).rolling(20).sum() / v.rolling(20).sum().replace(0, np.nan)) - 1) * 100
    cci_ma = tp.rolling(20).mean()
    out["cci20"] = (tp - cci_ma) / (0.015 * (tp - cci_ma).abs().rolling(20).mean()).replace(0, np.nan)
    out["williams_r"] = -100 * (hh - c) / (hh - ll).replace(0, np.nan)
    return out.replace([np.inf, -np.inf], np.nan)


TECH_LABELS = {
    "rsi14": ("RSI (14)", "Above 70 often called overbought, below 30 oversold"),
    "macd_hist_pct": ("MACD histogram (% of price)", "Positive = short-term momentum above its signal line"),
    "bb_pctb": ("Bollinger %B", "0 = at lower band, 1 = at upper band"),
    "stoch_k": ("Stochastic %K", "Position of close within the 14-day range"),
    "atr_pct": ("ATR (% of price)", "Typical daily range - a volatility gauge"),
    "adx14": ("ADX (14)", "Trend strength (not direction); > 25 = trending"),
    "obv_slope": ("OBV slope (20d)", "Volume flowing in (+) or out (-)"),
    "roc_21": ("ROC 1M %", "Rate of change over 21 trading days"),
    "ema20_gap": ("vs EMA20 %", "Distance from the 20-day exponential average"),
    "sma200_gap": ("vs SMA200 %", "Distance from the 200-day average"),
    "vwap20_gap": ("vs VWAP20 %", "Distance from the 20-day volume-weighted average price"),
    "cci20": ("CCI (20)", "Commodity Channel Index"),
    "williams_r": ("Williams %R", "-100 to 0; near 0 = close at range high"),
    "vol_21": ("Volatility 1M %", "Annualised"),
}
