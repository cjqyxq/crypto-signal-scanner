"""BingX LONG experiments exclusively in confirmed BTC 4h turnaround or uptrend.

Frozen prospective alternatives to old quarantined unfiltered LONGs. An alias
is registered only after BTC 4H candles CLOSED before its own signal close.
Two different model IDs for REVERSAL and UPTREND, never overlapping on a
single candidate. No hindsight, no real orders, no attribution to legacy PnL.
"""
from math import isfinite

VERSION="BULL_LONG_TWO_REGIMES_V1_FROZEN"
STEP4H=14_400_000
FRAME_STEPS={"15m":900_000,"1h":3_600_000}
MIN_CLOSED_PER_ARM=30
# Existing LONG definitions only; original PAPER model remains quarantined.
BASE_HOLDS={
    "ROLLING_VWAP_REV_LONG_15M":48,
    "MTF_ALIGNED_TREND_PROXY_LONG_15M":48,
    "EMA_PULLBACK_LONG_1H":12,
    "SWEEP_REVERSAL_LONG_1H":12,
    "LEADER_RELATIVE_STRENGTH_PROXY_LONG_1H":12,
    "BB_SQUEEZE_LONG_1H":12,
    "FAILED_BREAKDOWN_LONG_1H":12,
}
REVERSAL="BTC_BULL_REVERSAL"
UPTREND="BTC_BULL_UPTREND"
PREFIX={REVERSAL:"BULL_REV_V1_",UPTREND:"BULL_TREND_V1_"}
ALIASES={mode:{original:prefix+original for original in BASE_HOLDS}
         for mode,prefix in PREFIX.items()}
ALIAS_HOLDS={alias:hold for names in ALIASES.values()
             for source,alias in names.items()
             for hold in [BASE_HOLDS[source]]}
ALIAS_NAMES=tuple(ALIAS_HOLDS)


def _asof_btc(market,cutoff_ms):
    if not isinstance(cutoff_ms,int) or cutoff_ms<=0:
        return None,"INVALID_SIGNAL_CLOSE"
    source=market.get(("BTC","4h")) or []
    bars=sorted((x for x in source if isinstance(x.get("t"),int)
                 and x["t"]+STEP4H<=cutoff_ms),
                key=lambda x:x["t"])
    if len(bars)<40:return None,"INSUFFICIENT_BTC_4H_HISTORY"
    tail=bars[-80:]
    if cutoff_ms-(tail[-1]["t"]+STEP4H)>=STEP4H:
        return None,"STALE_LAST_BTC_4H"
    if any(tail[i]["t"]-tail[i-1]["t"]!=STEP4H
           for i in range(1,len(tail))):
        return None,"GAPPED_BTC_4H"
    if any(not isinstance(x.get("c"),(int,float)) or
           not isfinite(x["c"]) or x["c"]<=0 for x in tail):
        return None,"INVALID_BTC_PRICES"
    return tail,None


def identify(market, signal_close_ms):
    """At most one bullish mode, observed with no BTC candle from the future."""
    basic={"version":VERSION,"source":"BingX",
           "signal_close_ms":signal_close_ms,"mode":None,
           "status":"UNVERIFIED","live_allowed":False,
           "btc_bars_from_future_used":False}
    bars,err=_asof_btc(market,signal_close_ms)
    if err:return {**basic,"reason":err}
    ema=[];v=bars[0]["c"];a=2/21
    for b in bars:
        v=v+a*(b["c"]-v);ema.append(v)
    bull=[False]*len(bars)
    bear=[False]*len(bars)
    for i in range(3,len(bars)):
        bull[i]=bars[i]["c"]>ema[i] and ema[i]>ema[i-3]
        bear[i]=bars[i]["c"]<ema[i] and ema[i]<ema[i-3]
    last_closed=bars[-1]["t"]+STEP4H
    evidence={"btc_4h_last_closed_ms":last_closed,
              "btc_4h_close_vs_ema20_pct":round((bars[-1]["c"]/ema[-1]-1)*100,4),
              "btc_ema20_slope_3bars_pct":round((ema[-1]/ema[-4]-1)*100,4),
              "last_2_bars_bull":bool(all(bull[-2:])),
              "last_3_bars_bull":bool(all(bull[-3:])),
              "prior_8_bars_include_bear":bool(any(bear[-10:-2]))}
    if not all(bull[-2:]):
        return {**basic,**evidence,"status":"NO_CONFIRMED_BULL_REGIME",
                "reason":"REQUIRES_TWO_CONSECUTIVE_CLOSED_BULL_4H_BARS"}
    if not bull[-3] and any(bear[-10:-2]):
        return {**basic,**evidence,"mode":REVERSAL,
                "status":"REGIME_CONFIRMED",
                "reason":"FIRST_TWO_BULL_AFTER_RECENT_BEAR"}
    if all(bull[-3:]):
        return {**basic,**evidence,"mode":UPTREND,
                "status":"REGIME_CONFIRMED",
                "reason":"THREE_OR_MORE_CONSECUTIVE_BULL_4H_CLOSES"}
    return {**basic,**evidence,"status":"NO_CONFIRMED_BULL_REGIME",
            "reason":"BULL_TRANSITION_WITHOUT_PRIOR_VERIFIED_BEAR"}


def promote(candidate,market):
    name=candidate.get("strategy")
    if name not in BASE_HOLDS or candidate.get("source")!="BingX":
        return None,{"status":"NOT_IN_BULL_LONG_SOURCE_SCOPE"}
    frame=candidate.get("frame");signal=candidate.get("signal_open_ms")
    if (frame not in FRAME_STEPS or not isinstance(signal,int)
            or signal%FRAME_STEPS[frame] or candidate.get("side")!="LONG"):
        return None,{"status":"INVALID_LONG_CANDIDATE_METADATA"}
    cutoff=signal+FRAME_STEPS[frame]
    observed=market.get((candidate.get("symbol"),frame)) or []
    if not observed or observed[-1].get("t")!=signal:
        return None,{"status":"NATIVE_LONG_SIGNAL_BAR_UNVERIFIED"}
    regime=identify(market,cutoff)
    if regime["status"]!="REGIME_CONFIRMED":
        return None,regime
    alias=ALIASES[regime["mode"]][name]
    return {**candidate,"strategy":alias,
            "original_quarantined_strategy":name,
            "bull_long_version":VERSION,"bull_mode_at_signal":regime,
            "live_allowed":False},regime


def promote_all(candidates,market, *, observe=None):
    out=[];summary={"source_setups":0,"regime_accepted":0,
                     "reversal_setups":0,"uptrend_setups":0,
                     "rejected_or_unverified":0}
    for c in candidates:
        if c.get("strategy") not in BASE_HOLDS:
            continue
        summary["source_setups"]+=1
        alt,regime=promote(c,market)
        if observe is not None:
            observe(c,alt,regime)
        if alt:
            out.append(alt);summary["regime_accepted"]+=1
            if regime["mode"]==REVERSAL:summary["reversal_setups"]+=1
            else:summary["uptrend_setups"]+=1
        else:summary["rejected_or_unverified"]+=1
    return out,summary


def report(paper_summary,created=None):
    by_mode={}
    for mode,models in ALIASES.items():
        by_mode[mode]={alias:paper_summary.get(alias,{
            "registered":0,"closed":0,"open":0,"pending":0,
            "win_rate_pct":None,"net_r":0})
            for alias in models.values()}
    return {"version":VERSION,"status":"TWO_FROZEN_PROSPECTIVE_LONG_PAPER_LANES",
            "modes":by_mode,"candidate_detection":created or {},
            "required_closed_per_arm":MIN_CLOSED_PER_ARM,
            "original_quarantined_long_rules_unchanged":True,
            "historical_unfiltered_long_losses_not_backfilled":True,
            "btc_regime_requires_two_or_three_closed_4h_bars":True,
            "live_enabled":False}
