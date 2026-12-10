"""V4 research-only market regime classifier. Closed candles only; no order decisions."""
from statistics import median

VERSION = "V4_REGIME_RESEARCH_V1"

def classify(closes):
    """Chronological closed-candle prices; 60+ observations required."""
    if len(closes) < 60 or any(not isinstance(x, (int, float)) or x <= 0 for x in closes):
        return {"regime": "UNKNOWN", "reason": "INSUFFICIENT_OR_INVALID_CANDLES"}
    fast = sum(closes[-20:]) / 20
    slow = sum(closes[-60:]) / 60
    momentum = closes[-1] / closes[-21] - 1
    deviations = [abs(closes[i] / closes[i-1] - 1) for i in range(-19, 0)]
    volatility = median(deviations)
    threshold = max(0.008, 3 * volatility)
    if fast > slow * 1.005 and momentum > threshold:
        regime = "UPTREND"
    elif fast < slow * 0.995 and momentum < -threshold:
        regime = "DOWNTREND"
    elif abs(momentum) < threshold and abs(fast / slow - 1) < 0.01:
        regime = "RANGE"
    else:
        regime = "TRANSITION"
    return {"regime": regime, "momentum_20": round(momentum, 6),
            "ma20_ma60_spread": round(fast / slow - 1, 6),
            "median_abs_return": round(volatility, 6), "version": VERSION}

def evaluate(btc_4h, btc_1d, eth_4h, eth_1d, symbol_4h):
    """Independent views, never hard-veto LONGs because BTC is down."""
    views = {"btc_4h": classify(btc_4h), "btc_1d": classify(btc_1d),
             "eth_4h": classify(eth_4h), "eth_1d": classify(eth_1d),
             "symbol_4h": classify(symbol_4h)}
    local = views["symbol_4h"]["regime"]
    if local == "UPTREND":
        candidates = ["EMA_PULLBACK_LONG", "LEADER_GROWTH_LONG", "BREAKOUT_RETEST_LONG"]
    elif local == "DOWNTREND":
        candidates = ["EMA_PULLBACK_SHORT", "BOUNCE_RESISTANCE_SHORT", "FLAG_4H_SHORT",
                      "PHOENIX_REVERSAL_LONG_RESEARCH"]
    elif local == "RANGE":
        candidates = ["VWAP_REVERSION_LONG", "VWAP_REVERSION_SHORT"]
    elif local == "TRANSITION":
        candidates = ["REVERSAL_4H_LONG_RESEARCH", "PHOENIX_REVERSAL_LONG_RESEARCH"]
    else:
        candidates = []
    return {"version": VERSION, "views": views, "research_candidates": candidates,
            "signal": "RESEARCH_ONLY", "risk_permission": False}
