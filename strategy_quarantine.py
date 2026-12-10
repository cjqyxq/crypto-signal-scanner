"""Frozen policy for NEW BingX PAPER signal generation only.

As-of snapshot: 2026-11-19T21:34:32Z. Never delete historical trades,
change existing stops, cancel already pending PAPER, or touch live trading.
A short losing sample is NOT proof of permanent unprofitability.
"""
VERSION="PAPER_STRATEGY_QUARANTINE_V1_2026_11_20"
SNAPSHOT_UTC="2026-11-19T21:34:32Z"
# (closed prospective PAPER, summed net R) at frozen snapshot.
QUARANTINED={
    "MTF_ALIGNED_TREND_PROXY_SHORT_15M":(34,-14.5411),
    "WATCH_PHOENIX_NO_BTC_PROXY_LONG_1H":(28,-10.1257),
    "WATCH_CONTINUATION_PROXY_SHORT_1H":(23,-5.2499),
    "BB_SQUEEZE_SHORT_1H":(20,-11.0175),
    "ROLLING_VWAP_REV_LONG_15M":(17,-8.3850),
    "MTF_ALIGNED_TREND_PROXY_LONG_15M":(16,-10.2130),
}
# Caution: inadequate sample. Paused, not labeled proven losers.
PAUSED={
    "BOUNCE_RESISTANCE_CONFIRMED_PROXY_SHORT_1H":(9,-4.5451),
    "EMA_PULLBACK_LONG_1H":(7,-4.5680),
    "BREAK_RETEST_SHORT_1H":(6,-5.3640),
    "SWEEP_REVERSAL_LONG_1H":(6,-0.9249),
    "BB_SQUEEZE_LONG_1H":(2,-2.1290),
    "FAILED_BREAKDOWN_LONG_1H":(2,-0.6120),
    "LEADER_RELATIVE_STRENGTH_PROXY_LONG_1H":(1,-1.1110),
    "WEAK_BREAKDOWN_RAW_SHORT_4H_PAPER":(2,-2.0910),
    "WEAK_BREAKDOWN_ALT_TREND_SHORT_4H_PAPER":(2,-2.0910),
    "WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER":(1,-1.0650),
    "TURTLE_SHORT_4H_55D_BEAR":(1,-1.0210),
}
# Only legacy or historical negative-stress evidence; not prospective proof.
SPECIAL_PAUSED={
    "OP_CRASH10_72H_SHORT_PAPER":"ONE_NEGATIVE_LEGACY_ENTRY_NOT_VALIDATED",
    "REVERSAL_LONG_4H_BINGX":"HISTORICAL_STRESS_PF_0_970_BELOW_ONE",
}
# 2026-11-22: User-authorized PAPER-only recheck of paused SHORT hypotheses.
# Keep losing unfiltered LONGs quarantined; they already have separate BTC bull-regime
# prospective aliases. No real trading or historical results are altered.
PAPER_RECHECK_SHORT=frozenset({
    "WATCH_CONTINUATION_PROXY_SHORT_1H",
    "BB_SQUEEZE_SHORT_1H",
    "MTF_ALIGNED_TREND_PROXY_SHORT_15M",
    "BOUNCE_RESISTANCE_CONFIRMED_PROXY_SHORT_1H",
    "BREAK_RETEST_SHORT_1H",
    "WEAK_BREAKDOWN_RAW_SHORT_4H_PAPER",
    "WEAK_BREAKDOWN_ALT_TREND_SHORT_4H_PAPER",
    "WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER",
    "TURTLE_SHORT_4H_55D_BEAR",
})
DISABLED=(frozenset(QUARANTINED)|frozenset(PAUSED)|frozenset(SPECIAL_PAUSED))-PAPER_RECHECK_SHORT

def status(name):
    if name in PAPER_RECHECK_SHORT:return "PAPER_RECHECK_ACTIVE_HISTORICAL_LOSSES_RETAINED"
    if name in QUARANTINED:return "QUARANTINED_LOSING_PAPER_NO_NEW_SIGNALS"
    if name in PAUSED or name in SPECIAL_PAUSED:
        return "PAUSED_SMALL_SAMPLE_OR_WEAK_STRESS_NO_NEW_SIGNALS"
    return "ACTIVE_RESEARCH_PAPER"

def filter_candidates(candidates):
    active=[];blocked={}
    for c in candidates:
        name=c.get("strategy")
        if name in DISABLED:blocked[name]=blocked.get(name,0)+1
        else:active.append(c)
    return active,blocked

def describe():
    return {"version":VERSION,"asof_snapshot_utc":SNAPSHOT_UTC,
      "status":"SELECTIVE_SHORT_PAPER_RECHECK_NO_LIVE",
      "paper_recheck_short":sorted(PAPER_RECHECK_SHORT),
      "quarantined":{k:{"closed_prospective":n,"net_r_prospective":r,
                        "new_signals_allowed":k in PAPER_RECHECK_SHORT} for k,(n,r) in QUARANTINED.items()},
      "paused_small_sample":{k:{"closed_prospective":n,"net_r_prospective":r,
                                "new_signals_allowed":k in PAPER_RECHECK_SHORT} for k,(n,r) in PAUSED.items()},
      "paused_other_reasons":dict(SPECIAL_PAUSED),
      "existing_paper_trades_continue_settling":True,
      "raw_history_not_deleted":True,"live_trading_changed":False,
      "not_permanent_proof_of_unprofitability":True,
      "paper_recheck_since_utc":"2026-11-22T11:22:38Z",
      "historical_and_new_recheck_results_must_be_reported_separately":True}
