"""Three frozen SMC/ICT-inspired SHORT research proxies. Native BingX 15m only.

NOT a reconstruction of the private screenshot indicator. All rules are defined
here before any prospective sample is accumulated. No live order code.
BOS = close under a previously CONFIRMED swing low (2 left / 2 right),
with bearish impulse and volume. Only a later completed 15m candle may
retest a pre-existing bearish Order Block and/or bearish Fair Value Gap.
Every detection uses bars closed at the signal's own close: no hindsight.
"""
from math import isfinite

STEP = 900_000
VERSION = "SMC_BOS_OB_FVG_SHORT_15M_V1_FROZEN"
OB = "SMC_BOS_OB_SHORT_15M"
FVG = "SMC_BOS_FVG_SHORT_15M"
BOTH = "SMC_BOS_OB_FVG_SHORT_15M"
NAMES = (OB, FVG, BOTH)
TARGET_R = 3.0
MIN_BARS = 100


def _mean_volume(rows):
    return sum(b["v"] for b in rows) / len(rows) if rows else 0.0


def _atr(rows, index):
    if index < 20:
        return None
    trs = []
    for i in range(index - 13, index + 1):
        b = rows[i]
        previous = rows[i - 1]["c"]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - previous),
                       abs(b["l"] - previous)))
    return sum(trs) / len(trs)


def _swing_support(rows, break_index):
    # A two-right-bar swing must already have been confirmed before BOS.
    for i in range(break_index - 3, max(2, break_index - 36) - 1, -1):
        low = rows[i]["l"]
        if (low < min(rows[i-2]["l"], rows[i-1]["l"])
                and low < min(rows[i+1]["l"], rows[i+2]["l"])):
            return low, i
    return None, None


def _bearish_fvg(rows, break_index, signal_index, atr_at_break):
    # First.low > third.high in a 3-candle bearish displacement.
    # The gap must exist BEFORE the signal/retest candle.
    for k in range(break_index, min(break_index + 3, signal_index - 1) + 1):
        if k < 2:
            continue
        lower, upper = rows[k]["h"], rows[k-2]["l"]
        width = upper - lower
        if 0.12 * atr_at_break <= width <= 1.5 * atr_at_break:
            if all(b["h"] < lower for b in rows[k+1:signal_index]):
                return (lower, upper), k
    return None, None


def _bearish_ob(rows, break_index, signal_index):
    # Last bullish body ahead of bearish BOS. A later first revisit must be
    # after the BOS, not a pre-break or same-candle "limit fill".
    for i in range(break_index - 1, max(0, break_index - 6) - 1, -1):
        b = rows[i]
        if b["c"] <= b["o"]:
            continue
        lower, upper = b["o"], b["c"]
        if all(x["h"] < lower for x in rows[break_index+1:signal_index]):
            return (lower, upper), i
        return None, None
    return None, None


def _valid(rows):
    if len(rows) < MIN_BARS:
        return False
    for b in rows[-60:]:
        if (not isinstance(b.get("t"), int) or b["t"] % STEP
                or any(not isinstance(b.get(k), (int, float))
                       or not isfinite(b[k]) for k in ("o", "h", "l", "c", "v"))
                or min(b["o"], b["h"], b["l"], b["c"]) <= 0
                or b["v"] < 0 or b["l"] > min(b["o"], b["c"])
                or b["h"] < max(b["o"], b["c"])):
            return False
    return all(rows[i]["t"] - rows[i-1]["t"] == STEP
               for i in range(len(rows)-59, len(rows)))


def at_signal(symbol, market, signal_open_ms):
    """Historical as-of-cutoff evaluation; no bar after signal may be read."""
    status = {name: "NATIVE_15M_DATA_MISSING" for name in NAMES}
    raw = market.get((symbol, "15m"))
    if not raw or not isinstance(signal_open_ms, int):
        return [], status
    rows = [b for b in raw if isinstance(b.get("t"), int)
            and b["t"] <= signal_open_ms]
    if not rows or rows[-1]["t"] != signal_open_ms:
        return [], status
    if not _valid(rows):
        return [], {name: "INSUFFICIENT_OR_GAPPED_NATIVE_15M" for name in NAMES}
    status = {name: "CHECKED_NO_SIGNAL" for name in NAMES}
    last = rows[-1]
    if last["c"] >= last["o"]:
        return [], status
    current_atr = _atr(rows, len(rows) - 1)
    current_volume = _mean_volume(rows[-21:-1])
    if (not current_atr or not current_volume
            or last["v"] < 1.10 * current_volume):
        return [], status

    n = len(rows)
    for j in range(n - 3, max(40, n - 9) - 1, -1):
        breakbar = rows[j]
        a = _atr(rows, j)
        if not a or a <= 0:
            continue
        support, swing = _swing_support(rows, j)
        if support is None:
            continue
        bos_volume = _mean_volume(rows[j-20:j])
        if (not bos_volume or breakbar["v"] < 1.1 * bos_volume
                or breakbar["c"] >= breakbar["o"]
                or breakbar["o"] - breakbar["c"] < 0.5 * a
                or breakbar["c"] > support - 0.1 * a
                or rows[j-1]["c"] < support
                or last["c"] >= support):
            continue

        ob, ob_index = _bearish_ob(rows, j, n - 1)
        gap, gap_index = _bearish_fvg(rows, j, n - 1, a)
        ob_retest = bool(ob and last["h"] >= ob[0] and last["c"] < ob[0])
        gap_retest = bool(gap and last["h"] >= gap[0] and last["c"] < gap[0])
        # Three independent arms, including the intersection. Avoid cherry
        # picking a different break-event for each strategy.
        detected = []
        if ob_retest:
            detected.append((OB, ob[1]))
        if gap_retest:
            detected.append((FVG, gap[1]))
        if ob_retest and gap_retest:
            detected.append((BOTH, max(ob[1], gap[1])))
        if not detected:
            continue

        out = []
        for name, zone_high in detected:
            stop = max(last["h"], zone_high) + 0.15 * current_atr
            risk = stop - last["c"]
            take = last["c"] - TARGET_R * risk
            # Exclude extremely tight stops and huge gap/risk setups.
            if (not isfinite(stop) or not isfinite(take)
                    or take <= 0 or not 0.003 <= risk / last["c"] <= 0.06):
                continue
            evidence = {
                "rule_version": VERSION,
                "bos_bar_open_ms": breakbar["t"],
                "confirmed_swing_open_ms": rows[swing]["t"],
                "bos_support": round(support, 10),
                "ob_bar_open_ms": rows[ob_index]["t"] if ob_index is not None else None,
                "ob_zone": list(ob) if ob else None,
                "fvg_bar_open_ms": rows[gap_index]["t"] if gap_index is not None else None,
                "fvg_zone": list(gap) if gap else None,
                "retest_bar_open_ms": last["t"],
                "both_require_same_retest_bar": name == BOTH,
                "reward_r": TARGET_R,
                "future_candles_used": False,
            }
            out.append({"strategy": name, "symbol": symbol, "source": "BingX",
                        "frame": "15m", "side": "SHORT",
                        "signal_open_ms": last["t"], "reference_close": last["c"],
                        "stop": stop, "take": take,
                        "smc_rule_version": VERSION, "smc_evidence": evidence,
                        "live_allowed": False})
            status[name] = "CANDIDATE"
        return out, status
    return [], status


def latest(symbol, market):
    rows = market.get((symbol, "15m"))
    if not rows:
        return [], {name: "NATIVE_15M_DATA_MISSING" for name in NAMES}
    return at_signal(symbol, market, rows[-1]["t"])
