"""Six-role deterministic decision council for prospective BingX PAPER candidates.

The roles are independent *checks*, not six autonomous language models.
All exchange price context is native BingX and cut to signal candle close.
Order book may be observed after signal but BEFORE a future hypothetical entry;
it never proves execution. No verified news feed, no private account access,
no exchange orders and no live authority. Raw PAPER log is always unchanged.
"""
from math import isfinite
from paper_journal import STEPS
from vwap_trend_modes import evaluate as vwap_mode, VWAP_LONG, VWAP_SHORT, VERSION as VWAP_VERSION
from smart_money_radar import TECH_NAMES as RADAR_TECH, VERSION as RADAR_VERSION

VERSION = "SIX_ROLE_PAPER_COUNCIL_V3_RISK_1_2_FROZEN"
CAPITAL_HYPOTHETICAL_USDT = 365.0
BASE_RISK_FRACTION = .01
ENHANCED_RISK_FRACTION = .02
MAX_PAPER_RISK_FRACTION = .02
HYPOTHETICAL_LEVERAGE_CAP = 5
# The 2% tier is a fixed, predeclared *PAPER scenario*, NOT live permission.
# Actual combined risk is capped separately by prospective portfolio_pilot.
ENHANCED_RESEARCH_MODELS = (VWAP_LONG, VWAP_SHORT) + __import__(
    "smc_probes", fromlist=["NAMES"]).NAMES
MIN_RR = 1.3
MIN_STOP_PCT = .003
MAX_STOP_PCT = .06
MAX_BOOK_SPREAD_BPS = 20
MIN_BOOK_DEPTH_USDT = 500
MAX_BOOK_SWEEP_BPS = 20
TREND_FOLLOWING = (VWAP_LONG, VWAP_SHORT,
                   "EMA_PULLBACK_SHORT_1H","EMA_PULLBACK_LONG_1H",
                   "MTF_ALIGNED_TREND_PROXY_LONG_15M",
                   "MTF_ALIGNED_TREND_PROXY_SHORT_15M")
DECISIONS = ("PAPER_PASS","PAPER_BLOCK","PAPER_REVIEW")


def _finite(v):
    return isinstance(v,(int,float)) and not isinstance(v,bool) and isfinite(v)


def _asof_signal(candidate, market):
    sym,tf,t=(candidate.get("symbol"),candidate.get("frame"),
              candidate.get("signal_open_ms"))
    if tf not in STEPS or not isinstance(t,int):
        return None
    data=market.get((sym,tf)) or []
    bars=[x for x in data if isinstance(x.get("t"),int) and x["t"]<=t]
    step=STEPS[tf]
    if len(bars)<31 or bars[-1]["t"]!=t:
        return None
    recent=bars[-31:]
    if any(recent[i]["t"]-recent[i-1]["t"]!=step
           for i in range(1,len(recent))):
        return None
    if any(not all(_finite(r.get(k)) for k in ("o","h","l","c","v"))
           or r["c"]<=0 or r["o"]<=0 or r["v"]<0
           for r in recent):
        return None
    return recent


def _btc_at_signal(market, cutoff_ms):
    step=STEPS["4h"]
    raw=market.get(("BTC","4h")) or []
    bars=[b for b in raw
          if isinstance(b.get("t"),int) and b["t"]+step<=cutoff_ms]
    if len(bars)<26:
        return {"status":"UNVERIFIED_NO_CLOSED_BTC_HISTORY"}
    bars=bars[-80:]
    if cutoff_ms-(bars[-1]["t"]+step)>=step:
        return {"status":"UNVERIFIED_STALE_BTC_4H"}
    closes=[b.get("c") for b in bars]
    if not all(_finite(c) and c>0 for c in closes):
        return {"status":"UNVERIFIED_INVALID_BTC_CLOSE"}
    a=2/21
    v=closes[0]
    e=[]
    for p in closes:
        v=a*p+(1-a)*v
        e.append(v)
    direction=("BULL" if closes[-1]>e[-1] and e[-1]>e[-4]
               else "BEAR" if closes[-1]<e[-1] and e[-1]<e[-4]
               else "MIXED")
    return {"status":"VERIFIED_CLOSED_BTC_4H","direction":direction,
            "last_closed_ms":bars[-1]["t"]+step}


def _book_check(book, close_ms, observed_ms):
    if not isinstance(book,dict) or book.get("status")!="OK":
        return "UNVERIFIED_NO_SYNCHRONIZED_BOOK"
    event=book.get("observed_ms")
    if not isinstance(event,int) or event<close_ms or event>observed_ms:
        return "UNVERIFIED_BOOK_TIMING"
    spread=book.get("spread_bps")
    bid=book.get("bid_depth_within_0_5pct_usdt")
    ask=book.get("ask_depth_within_0_5pct_usdt")
    costs=(book.get("buy_sweep_cost_bps"),book.get("sell_sweep_cost_bps"))
    if not all(_finite(z) and z>=0 for z in (spread,bid,ask,*costs)):
        return "UNVERIFIED_BOOK_METRICS"
    if spread>MAX_BOOK_SPREAD_BPS:
        return "BLOCK_WIDE_SPREAD"
    if min(bid,ask)<MIN_BOOK_DEPTH_USDT:
        return "BLOCK_THIN_BOOK"
    if max(costs)>MAX_BOOK_SWEEP_BPS:
        return "BLOCK_HIGH_SWEEP_COST"
    return "PUBLIC_SNAPSHOT_ACCEPTABLE_NOT_FILL_PROOF"


def evaluate(candidate, market, book, journal, observed_ms):
    """An immutable evaluation at first observation; no hindsight rerating."""
    symbol=candidate.get("symbol")
    frame=candidate.get("frame")
    t=candidate.get("signal_open_ms")
    name=candidate.get("strategy")
    side=candidate.get("side")
    key=f"{symbol}:{frame}:{name}:{t}"
    step=STEPS.get(frame)
    cutoff=t+step if step and isinstance(t,int) else None
    row={"version":VERSION,"id":key,
         "signal_close_ms":cutoff,"decision_observed_ms":observed_ms,
         "source":"BingX" if candidate.get("source")=="BingX" else "UNVERIFIED",
         "paper_only":True,"live_allowed":False,
         "rules_not_learned_from_outcomes":True,
         "real_equity_known":False}
    block=[]
    uncertain=[]
    native=_asof_signal(candidate,market) if candidate.get("source")=="BingX" else None
    if (not isinstance(observed_ms,int) or not step or not isinstance(t,int)
            or cutoff is None or observed_ms<cutoff
            or observed_ms>=cutoff+step):
        uncertain.append("OBSERVATION_NOT_IN_VALID_POST_CLOSE_WINDOW")
    if not native:
        uncertain.append("MISSING_NATIVE_COMPLETED_SIGNAL_HISTORY")
    scouting={"role":"SCOUT","status":"UNVERIFIED"}
    volume_ratio=None
    if native:
        prior=sum(b["v"] for b in native[-21:-1])/20
        volume_ratio=native[-1]["v"]/prior if prior>0 else None
        scouting={"role":"SCOUT","status":(
            "VOLUME_CONFIRMED" if volume_ratio is not None and volume_ratio>=1.1
            else "VOLUME_WEAK_OR_UNVERIFIED"),
            "volume_ratio":round(volume_ratio,4) if volume_ratio is not None else None,
            "native_closed_bar_ms":native[-1]["t"]+step}
        if volume_ratio is None:
            uncertain.append("NO_VOLUME_BASELINE")
        elif volume_ratio<1.1:
            block.append("WEAK_VOLUME_BEL0W_1_1X")
    news={"role":"NEWS","status":"NO_CONNECTED_VERIFIED_NEWS_FEED",
          "checked_public_announcements":False,
          "news_verified":False,"veto_supported":False,
          "note":"Unknown news is NOT evidence of no news"}
    btc=_btc_at_signal(market,cutoff) if cutoff else {
        "status":"UNVERIFIED_SIGNAL_CUTOFF"}
    trend=btc.get("direction")
    analyst={"role":"TECHNICAL_ANALYST",
             "btc_4h":btc,
             "signal_strategy":name,
             "native_signal_verified":bool(native)}
    if btc["status"]!="VERIFIED_CLOSED_BTC_4H":
        uncertain.append("BTC_4H_REGIME_UNVERIFIED")
    if name in (VWAP_LONG,VWAP_SHORT):
        mode=vwap_mode(candidate,market)
        analyst["frozen_vwap_mode"]=mode
        if mode.get("version")==VWAP_VERSION:
            if mode.get("status")=="REJECT_OPPOSITE_TREND":
                block.append("FROZEN_VWAP_DIRECTION_OPPOSES_TREND")
            elif mode.get("status")!="PASS_TREND_MODE":
                uncertain.append("VWAP_TREND_MODE_NOT_CONFIRMED")
        else:
            uncertain.append("VWAP_MODE_NOT_VERIFIED")
    elif name in TREND_FOLLOWING and trend in ("BEAR","BULL","MIXED"):
        matching=(side=="LONG" and trend=="BULL") or (
                  side=="SHORT" and trend=="BEAR")
        if trend=="MIXED":
            uncertain.append("BTC_TREND_MIXED")
        elif not matching:
            block.append("BTC_TREND_OPPOSES_TREND_FOLLOWING_MODEL")
    elif trend in ("BEAR","BULL"):
        analyst["trend_is_context_not_reversal_veto"]=True

    ref=candidate.get("reference_close")
    stop=candidate.get("stop")
    take=candidate.get("take")
    valid_bracket=(side in ("LONG","SHORT") and
       all(_finite(x) and x>0 for x in (ref,stop,take)) and
       ((stop<ref<take) if side=="LONG" else (take<ref<stop)))
    reward_r=None
    risk_pct=None
    virtual_nominal=None
    if not valid_bracket:
        block.append("INVALID_ENTRY_STOP_TARGET_BRACKET")
    else:
        risk_distance=abs(ref-stop)
        reward_r=abs(take-ref)/risk_distance
        risk_pct=risk_distance/ref
        if risk_pct<MIN_STOP_PCT or risk_pct>MAX_STOP_PCT:
            block.append("STOP_OUTSIDE_FROZEN_0_3_TO_6PCT_BAND")
        if reward_r<MIN_RR:
            block.append("REWARD_RISK_BELOW_1_3")
        # Allocation is chosen AFTER independent vetoes and portfolio checks.
        # No live position size or actual fill is inferred here.
    book_status=_book_check(book,cutoff,observed_ms) if cutoff else "UNVERIFIED_CUTOFF"
    if book_status.startswith("BLOCK_"):
        block.append(book_status)
    elif book_status.startswith("UNVERIFIED"):
        uncertain.append(book_status)

    trades=journal.get("trades",[]) if isinstance(journal,dict) else []
    registration=next((z for z in trades if z.get("id")==key),None)
    if not registration or registration.get("entry_policy")!="OBSERVED_NEXT_FUTURE_OPEN":
        uncertain.append("NO_TIMESTAMPED_PROSPECTIVE_RAW_PAPER_RECORD")
    else:
        if registration.get("registered_at_ms",0)>observed_ms:
            uncertain.append("JOURNAL_REGISTRATION_AFTER_COUNCIL_OBSERVATION")
        if (registration.get("entry_ms") is not None
                and registration["entry_ms"]<=observed_ms):
            uncertain.append("PAPER_ENTRY_ALREADY_OCCURRED_BEFORE_COUNCIL")
    virtual_overlap=sum(1 for z in trades
        if z.get("id")!=key and z.get("symbol")==symbol
        and z.get("side")==side and z.get("status") in ("pending","open"))
    # Raw experiment trades are alternatives, not an executable portfolio.
    # Never award the larger PAPER budget if the model has a known veto,
    # missing market evidence, or an overlapping virtual experiment.
    good_book = (book_status=="PUBLIC_SNAPSHOT_ACCEPTABLE_NOT_FILL_PROOF"
        and book["spread_bps"]<=10
        and min(book["bid_depth_within_0_5pct_usdt"],
                book["ask_depth_within_0_5pct_usdt"])>=1500
        and max(book["buy_sweep_cost_bps"],
                book["sell_sweep_cost_bps"])<=10)
    high_confidence_tier = (
        not block and not uncertain and valid_bracket
        and name in ENHANCED_RESEARCH_MODELS
        and trend in ("BEAR","BULL")
        and ((side=="SHORT" and trend=="BEAR") or
             (side=="LONG" and trend=="BULL"))
        and volume_ratio is not None and volume_ratio>=1.5
        and reward_r is not None and reward_r>=2
        and good_book and virtual_overlap==0)
    risk_fraction = ENHANCED_RISK_FRACTION if high_confidence_tier else BASE_RISK_FRACTION
    risk_budget = CAPITAL_HYPOTHETICAL_USDT*risk_fraction
    if valid_bracket:
        # +0.2% is a stylized cost buffer, NOT guaranteed slippage.
        virtual_nominal=risk_budget/(risk_pct+.002)
        if virtual_nominal>CAPITAL_HYPOTHETICAL_USDT*HYPOTHETICAL_LEVERAGE_CAP:
            block.append("VIRTUAL_NOTIONAL_EXCEEDS_5X_REFERENCE_EQUITY")
    risk_manager={"role":"RISK_MANAGER",
                  "status":"HYPOTHETICAL_ONLY_NO_LIVE_ACCOUNT",
                  "reference_equity_usdt":CAPITAL_HYPOTHETICAL_USDT,
                  "budget_pct":risk_fraction*100,
                  "risk_budget_usdt":round(risk_budget,4),
                  "base_budget_pct":BASE_RISK_FRACTION*100,
                  "conditional_budget_pct":ENHANCED_RISK_FRACTION*100,
                  "absolute_paper_risk_cap_pct":MAX_PAPER_RISK_FRACTION*100,
                  "risk_tier":"ENHANCED_2PCT_PAPER" if high_confidence_tier else "BASE_1PCT_PAPER",
                  "enhanced_tier_conditions_met":high_confidence_tier,
                  "active_virtual_same_symbol_side_overlap":virtual_overlap,
                  "virtual_nominal_usdt":round(virtual_nominal,2)
                    if virtual_nominal is not None else None,
                  "leverage_cap_assumption":HYPOTHETICAL_LEVERAGE_CAP,
                  "stop_distance_pct":round(100*risk_pct,3)
                    if risk_pct is not None else None,
                  "reward_r":round(reward_r,3) if reward_r is not None else None,
                  "raw_paper_same_coin_side_overlap":virtual_overlap,
                  "portfolio_correlation_verified":False,
                  "real_account_positions_checked":False,
                  "separate_portfolio_total_cap_pct":2.0,
                  "council_is_not_portfolio_allocator":True,
                  "live_risk_approved":False}
    # Mandatory devil's advocate: three truthful checks, never fabricated news.
    skeptic={"role":"DEVILS_ADVOCATE",
            "status":"CRITICAL_REVIEW_COMPLETED",
            "three_independent_objections":[
                {"check":"TREND",
                 "finding":"BTC_4H_"+str(trend) if trend else btc["status"],
                 "veto":any("TREND" in b or "VWAP" in b for b in block)},
                {"check":"LIQUIDITY_AND_FILL",
                 "finding":book_status,
                 "veto":book_status.startswith("BLOCK_")},
                {"check":"ENTRY_RISK_AND_INFORMATION",
                 "finding":"NEWS_UNVERIFIED; virtual stops can slip; "+
                            ("BRACKET_RISK_REVIEWED" if valid_bracket
                             else "INVALID_BRACKET"),
                 "veto":not valid_bracket}
            ],
            "hard_veto_reasons":sorted(set(block)),
            "unverified_reasons":sorted(set(uncertain))}
    if block:
        verdict="PAPER_BLOCK"
    elif uncertain:
        verdict="PAPER_REVIEW"
    else:
        verdict="PAPER_PASS"
    execution={"role":"EXECUTION_AND_LOGGER",
               "status":"RAW_PAPER_JOURNAL_LINKED" if registration else
                        "NO_RAW_PAPER_RECORD",
               "raw_paper_id":key if registration else None,
               "original_trade_untouched":True,
               "simulated_next_open_only":True,
               "real_order_submitted":False,
               "hypothetical_entry_not_proven":True}
    row.update({"status":verdict,
        "scout":scouting,"news":news,"analyst":analyst,
        "skeptic":skeptic,"risk_manager":risk_manager,
        "executor_logger":execution,
        "hard_veto_reasons":sorted(set(block)),
        "unverified_reasons":sorted(set(uncertain)),
        "independent_human_review_required_for_live":True,
        "claim_of_profitable_strategy":False})
    return row
