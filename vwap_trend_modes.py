"""Forward-only VWAP direction regimes. Research labels, NEVER live orders.

LONG is eligible only when the last fully closed native BingX BTC 4H
candle is above EMA20 and EMA20 has risen over three 4H bars.
SHORT mirrors these conditions. Otherwise do not enable either mode.

The cutoff is the VWAP signal candle close, never observation or current time.
The screen is frozen on its first observation; prior trades are not relabeled.
"""
from math import isfinite

BTC_4H_MS = 4 * 60 * 60 * 1000
VWAP_LONG = "ROLLING_VWAP_REV_LONG_15M"
VWAP_SHORT = "ROLLING_VWAP_REV_SHORT_15M"
VERSION = "VWAP_TWO_TREND_MODES_V1_FROZEN"


def _label(status, side=None, mode=None, reason=None, **extra):
    return {"status": status, "mode": mode, "side": side,
            "reason": reason, "version": VERSION, "paper_only": True,
            "uses_future_bars": False, "live_allowed": False, **extra}


def _ema_series(closes, period=20):
    alpha = 2.0 / (period + 1)
    value = closes[0]
    result = []
    for price in closes:
        value = value + alpha * (price - value)
        result.append(value)
    return result


def evaluate(candidate, market):
    """Freeze a VWAP directional hypothesis from candles known at signal close."""
    name = candidate.get("strategy")
    if name not in (VWAP_LONG, VWAP_SHORT):
        return _label("NOT_IN_VWAP_SCOPE")
    side = "LONG" if name == VWAP_LONG else "SHORT"
    if (candidate.get("source") != "BingX"
            or candidate.get("side") != side
            or candidate.get("frame") != "15m"
            or not isinstance(candidate.get("signal_open_ms"), int)):
        return _label("UNVERIFIED_MODE", side, reason="INVALID_VWAP_METADATA")

    cutoff = candidate["signal_open_ms"] + 15 * 60 * 1000
    raw = market.get(("BTC", "4h")) or []
    bars = [b for b in raw
            if isinstance(b.get("t"), int)
            and b["t"] + BTC_4H_MS <= cutoff]
    bars.sort(key=lambda b: b["t"])
    # Enough pre-cutoff history to compute EMA20 and its 3-bar slope.
    if len(bars) < 26:
        return _label("UNVERIFIED_MODE", side, reason="INSUFFICIENT_CLOSED_BTC_4H")
    recent = bars[-80:]
    if (cutoff - (recent[-1]["t"] + BTC_4H_MS)) >= BTC_4H_MS:
        return _label("UNVERIFIED_MODE", side, reason="STALE_BTC_4H_BAR")
    if any(not isinstance(b.get("c"), (int, float))
           or not isfinite(b["c"]) or b["c"] <= 0 for b in recent):
        return _label("UNVERIFIED_MODE", side, reason="BAD_BTC_4H_CLOSE")

    closes = [float(b["c"]) for b in recent]
    ema = _ema_series(closes, 20)
    price = closes[-1]
    slope_3 = ema[-1] - ema[-4]
    if price > ema[-1] and slope_3 > 0:
        regime = "UPTREND"
    elif price < ema[-1] and slope_3 < 0:
        regime = "DOWNTREND"
    else:
        regime = "SIDEWAYS_OR_MIXED"

    mode = ("VWAP_LONG_UPTREND" if regime == "UPTREND"
            else "VWAP_SHORT_DOWNTREND" if regime == "DOWNTREND"
            else None)
    permitted = ((side == "LONG" and regime == "UPTREND")
                 or (side == "SHORT" and regime == "DOWNTREND"))
    status = ("PASS_TREND_MODE" if permitted
              else "PAUSE_NO_CLEAR_TREND" if regime == "SIDEWAYS_OR_MIXED"
              else "REJECT_OPPOSITE_TREND")
    return _label(
        status, side, mode=mode, reason=None if permitted else regime,
        btc_regime=regime,
        btc_4h_last_closed_ms=recent[-1]["t"] + BTC_4H_MS,
        signal_close_ms=cutoff,
        btc_4h_price_vs_ema20_pct=round((price / ema[-1] - 1) * 100, 4),
        btc_ema20_slope_3bars_pct=round((ema[-1] / ema[-4] - 1) * 100, 4))
