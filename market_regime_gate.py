"""Forward-only market regime gate for selection; raw PAPER research is untouched.

The native BingX 4H bars are truncated to the candidate's signal close.
Nothing from a later completed bar is available to the decision.
This is NOT an order gate: live trading is disabled in the scanner.
"""
from collections import Counter
from math import isfinite

from market_regime_v4 import classify

VERSION = "MARKET_REGIME_PRIMARY_GATE_V1_20261123"
STEP_4H = 14_400_000
STEPS = {"15m": 900_000, "30m": 1_800_000, "1h": 3_600_000, "4h": STEP_4H}
BULL = "UPTREND"
BEAR = "DOWNTREND"


def _asof_4h(market, symbol, signal_close_ms):
    """Fail closed on missing, stale, non-native, or discontinuous 4H data."""
    bars = market.get((symbol, "4h"), [])
    if not isinstance(bars, list):
        return {"regime": "UNKNOWN", "reason": "MISSING_NATIVE_4H"}
    good = []
    for b in bars:
        if not isinstance(b, dict):
            continue
        t, c = b.get("t"), b.get("c")
        if (not isinstance(t, int) or isinstance(t, bool) or
                t % STEP_4H != 0 or not isinstance(c, (int, float)) or
                isinstance(c, bool) or not isfinite(c) or c <= 0):
            continue
        if t + STEP_4H <= signal_close_ms:
            good.append((t, float(c)))
    good.sort()
    if len(good) < 60:
        return {"regime": "UNKNOWN", "reason": "INSUFFICIENT_NATIVE_4H"}
    recent = good[-60:]
    if any(recent[i][0] - recent[i-1][0] != STEP_4H
           for i in range(1, len(recent))):
        return {"regime": "UNKNOWN", "reason": "NATIVE_4H_GAP"}
    last_close = recent[-1][0] + STEP_4H
    if not 0 <= signal_close_ms - last_close < STEP_4H:
        return {"regime": "UNKNOWN", "reason": "STALE_NATIVE_4H"}
    result = classify([x[1] for x in recent])
    return {"regime": result["regime"],
            "last_closed_bar_utc_ms": last_close,
            "reason": result.get("reason")}


def evaluate_candidate(candidate, market):
    """Conservative candidate-time filter for primary PAPER selection.

    Three independently observable contexts must agree:
    BTC 4H, ETH 4H, and the candidate instrument's own 4H.
    SHORT needs DOWNTREND across all three; LONG needs UPTREND.
    TRANSITION, RANGE, UNKNOWN, stale history => research-only.
    Exception-based reversal/contrarian research remains in raw PAPER.
    """
    c = candidate if isinstance(candidate, dict) else {}
    side, symbol, frame = c.get("side"), c.get("symbol"), c.get("frame")
    opened = c.get("signal_open_ms")
    fail = {"version": VERSION, "status": "RESEARCH_ONLY",
            "primary_eligible": False, "live_allowed": False}
    if (c.get("source") != "BingX" or not isinstance(symbol, str) or
            not symbol or side not in ("SHORT", "LONG") or
            frame not in STEPS or not isinstance(opened, int) or
            isinstance(opened, bool) or opened % STEPS[frame] != 0):
        return {**fail, "reason": "INVALID_OR_NON_NATIVE_SIGNAL"}
    signal_close_ms = opened + STEPS[frame]
    if signal_close_ms <= 0:
        return {**fail, "reason": "INVALID_SIGNAL_TIME"}
    views = {name: _asof_4h(market, name, signal_close_ms)
             for name in ("BTC", "ETH", symbol)}
    # Preserve distinct benchmark names even when symbol is BTC or ETH.
    three = {"btc_4h": views["BTC"]["regime"],
             "eth_4h": views["ETH"]["regime"],
             "symbol_4h": views[symbol]["regime"]}
    required = BEAR if side == "SHORT" else BULL
    blocking = [f"{name.upper()}_{regime}" for name, regime in three.items()
                if regime != required]
    allowed = not blocking
    return {"version": VERSION, "status": "PRIMARY_PASS" if allowed else "RESEARCH_ONLY",
            "primary_eligible": allowed,
            "reason": "ALL_NATIVE_4H_ALIGNED" if allowed else "|".join(blocking),
            "side": side, "signal_close_ms": signal_close_ms,
            "required_regime": required, "views": three,
            "live_allowed": False}


def summarize(journal):
    """Separate prospective eligible vs raw-research outcomes; no retroactive labels."""
    rows = journal.get("trades", []) if isinstance(journal, dict) else []
    labeled = [r for r in rows if isinstance(r, dict) and
               isinstance(r.get("market_regime_gate"), dict) and
               r["market_regime_gate"].get("version") == VERSION]
    eligible = [r for r in labeled if
                r["market_regime_gate"].get("status") == "PRIMARY_PASS"]
    research = [r for r in labeled if
                r['market_regime_gate'].get('status') != 'PRIMARY_PASS']
    def stats(items):
        closed = [r for r in items if r.get("status") == "closed" and
                  isinstance(r.get("net_r"), (int, float)) and
                  not isinstance(r.get("net_r"), bool) and isfinite(r["net_r"])]
        return {"registered": len(items), "closed": len(closed),
                "open": sum(r.get("status") == "open" for r in items),
                "pending": sum(r.get("status") == "pending" for r in items),
                "net_r_descriptive": round(sum(r["net_r"] for r in closed), 5)}
    return {"version": VERSION, "status": "FORWARD_ONLY_PAPER_SELECTION",
            "primary_eligible_research_not_live": stats(eligible),
            "research_only_not_primary": stats(research),
            "reasons_research_only": dict(Counter(
                r["market_regime_gate"].get("reason", "UNKNOWN")
                for r in research)),
            "unlabelled_historical_excluded": len(rows) - len(labeled),
            "all_existing_raw_paper_continues_settling": True,
            "overlapping_model_r_not_portfolio_pnl": True,
            "model_fills_not_verified": True, "live_trading_enabled": False}
