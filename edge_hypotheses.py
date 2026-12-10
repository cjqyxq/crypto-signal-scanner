"""Five predeclared, independent, prospective PAPER execution hypotheses.

Each arm is an alternative to an unfiltered 1%/2%-cap model and is NEVER
combined with another arm, the frozen V2/V3 portfolio, or LIVE positions.
One source candidate enters only on a timestamped first screening; no
historical backfill and no trade chosen from a known model outcome.

Retest uses LATER completed native BingX OHLCV and the bar AFTER confirmed
rejection. A bar with both SL and TP is exited SL-first. No real orders.
"""
from collections import Counter
from math import isfinite, sqrt
from paper_journal import STEPS, HOLDS, FEE, SLIP

VERSION="EDGE_EXECUTION_HYPOTHESES_V1_PAPER_ONLY"
STATE_KEY="edge_execution_hypotheses_v1"
MODELS=("EMA_PULLBACK_SHORT_1H","ROLLING_VWAP_REV_SHORT_15M",
        "BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H")
ARMS=("UNFILTERED_2SLOT","COST_25PCT_R","CRASH_REBREAK",
      "CORRELATION_ONE_CLUSTER","FAST_10MIN","RETEST_EMA20")
MAX_SLOTS=2
RETEST_WAIT_BARS=3
MAX_ROWS=1200
MIN_CLOSED=30


def finite(v):
    return isinstance(v,(int,float)) and not isinstance(v,bool) and isfinite(v)


def native(market,symbol,frame,signal_close_ms,exact_close=True):
    if frame not in STEPS:
        return []
    step=STEPS[frame]
    rows=market.get((symbol,frame)) or []
    eligible=[b for b in rows if isinstance(b.get("t"),int)
              and b["t"]+step<=signal_close_ms]
    if not eligible or (exact_close and eligible[-1]["t"]+step!=signal_close_ms):
        return []
    if signal_close_ms-(eligible[-1]["t"]+step)>=step:
        return []  # stale closed context is not evidence
    return eligible


def corr_btc_asof(market,symbol,signal_close_ms):
    """Pearson of the most recent 30 *aligned and closed* hourly log returns."""
    btc=native(market,"BTC","1h",signal_close_ms,exact_close=False)
    alt=native(market,symbol,"1h",signal_close_ms,exact_close=False)
    if len(btc)<31 or len(alt)<31:
        return None
    a={z["t"]:z["c"] for z in btc if finite(z.get("c")) and z["c"]>0}
    b={z["t"]:z["c"] for z in alt if finite(z.get("c")) and z["c"]>0}
    times=sorted(set(a)&set(b))[-31:]
    if len(times)<31 or any(times[i]-times[i-1]!=STEPS["1h"]
                            for i in range(1,len(times))):
        return None
    x=[a[times[i]]/a[times[i-1]]-1 for i in range(1,31)]
    y=[b[times[i]]/b[times[i-1]]-1 for i in range(1,31)]
    mx=sum(x)/30
    my=sum(y)/30
    xx=sum((v-mx)**2 for v in x)
    yy=sum((v-my)**2 for v in y)
    if xx<=0 or yy<=0:
        return None
    return round(sum((u-mx)*(v-my) for u,v in zip(x,y))/sqrt(xx*yy),5)


def observations(source,screen,market,books):
    """Inputs frozen on first observation; strictly no future bars."""
    symbol=source["symbol"]
    frame=source["frame"]
    close=source["signal_open_ms"]+STEPS[frame]
    candles=native(market,symbol,frame,close)
    if len(candles)<26:
        return None
    close_price=candles[-1]["c"]
    ema=candles[0]["c"]
    for z in candles[1:]:
        ema+=(2/21)*(z["c"]-ema)
    # Compare the CLOSE of the last signal bar with 24h earlier close.
    n24=24*STEPS["1h"]//STEPS[frame]
    change24=(close_price/candles[-n24-1]["c"]-1) if (
        len(candles)>n24 and candles[-n24-1]["c"]>0) else None
    prior=candles[-7:-1]
    # A rebound requires a LOW first and a HIGH on a LATER bar;
    # max(high)/min(low) alone invents rebounds in relentless downtrends.
    bounced=any(
        prior[j]["h"]>=prior[i]["l"]*1.01
        for i in range(len(prior)) for j in range(i+1,len(prior))
        if prior[i]["l"]>0
    )
    new_break=close_price<min(x["l"] for x in candles[-4:-1])
    book=books.get(symbol) or {}
    book_ms=book.get("observed_ms")
    valid_book=(book.get("status")=="OK" and isinstance(book_ms,int)
         and close<=book_ms<=screen["screen_observed_ms"]
         and screen["screen_observed_ms"]-book_ms<=5*60_000)
    spread=book.get("spread_bps")
    buy_sweep=book.get("buy_sweep_cost_bps")
    sell_sweep=book.get("sell_sweep_cost_bps")
    if not (valid_book and all(finite(x) and 0<=x<=500
             for x in (spread,buy_sweep,sell_sweep))):
        spread=buy_sweep=sell_sweep=None
    ref=source["reference_close"]
    stop=source["stop"]
    risk_bps=(stop-ref)/ref*10000
    # Book sweep already contains a half-spread component. Do NOT add
    # spread again, and do not double charge slippage already in PAPER.
    # Fees are additive; modeled slippage is a conservative lower bound.
    modeled_slippage_roundtrip_bps=2*source.get(
        "slippage_each_side",SLIP)*10000
    est_total_bps=(2*FEE*10000+max(
        modeled_slippage_roundtrip_bps,buy_sweep+sell_sweep)
                   if spread is not None else None)
    return {
        "signal_close_ms":close,
        "observation_delay_sec":round(
            (screen["screen_observed_ms"]-close)/1000,2),
        "24h_change_pct_at_signal":(
            round(change24*100,3) if change24 is not None else None),
        "recent_rebound_1pct_and_rebreak":bounced and new_break,
        "ema20_at_signal":round(ema,12),
        "retreat_level":round(ema,12) if ref<ema<stop else None,
        "spread_bps_at_screen":spread,
        "sell_sweep_bps_at_screen":sell_sweep,
        "buy_sweep_bps_at_screen":buy_sweep,
        "estimated_roundtrip_cost_bps":round(est_total_bps,3)
            if est_total_bps is not None else None,
        "estimated_cost_to_stop_ratio":round(
            est_total_bps/risk_bps,5)
            if est_total_bps is not None and risk_bps>0 else None,
        "btc_1h_return_correlation":corr_btc_asof(market,symbol,close),
        "signal_price":ref,
        "stop":stop,
        "take":source["take"],
        "frame":frame,
    }


def gate(arm,features):
    if arm=="UNFILTERED_2SLOT":
        return "PASS"
    if arm=="COST_25PCT_R":
        ratio=features["estimated_cost_to_stop_ratio"]
        spread=features["spread_bps_at_screen"]
        sweep=features["sell_sweep_bps_at_screen"]
        buy_sweep=features["buy_sweep_bps_at_screen"]
        if ratio is None:
            return "UNVERIFIED_BOOK_COST"
        return ("PASS" if ratio<=.25 and spread<=10
                and max(sweep,buy_sweep)<=15
                else "BLOCK_EXPENSIVE_EXECUTION")
    if arm=="CRASH_REBREAK":
        change=features["24h_change_pct_at_signal"]
        if change is None:
            return "UNVERIFIED_CLOSED_24H"
        return ("PASS" if change>-10 or features["recent_rebound_1pct_and_rebreak"]
                else "BLOCK_POST_CRASH_CHASE")
    if arm=="CORRELATION_ONE_CLUSTER":
        return ("PASS" if features["btc_1h_return_correlation"] is not None
                else "UNVERIFIED_30H_NATIVE_CORRELATION")
    if arm=="FAST_10MIN":
        delay=features["observation_delay_sec"]
        return "PASS" if 0<=delay<=600 else "BLOCK_LATE_SCREEN_OVER_10MIN"
    if arm=="RETEST_EMA20":
        return ("PASS" if features["retreat_level"] is not None
                else "NO_RETEST_ZONE_BETWEEN_SIGNAL_AND_STOP")
    raise ValueError("unknown experimental arm")


def active_retest_symbols(state):
    """Pin pending/virtual retest positions into native scan universe."""
    rows=((state.get(STATE_KEY) or {}).get("arms") or {}).get("RETEST_EMA20",[])
    return {e["symbol"] for e in rows
            if e.get("decision")=="SELECTED" and
            e.get("retest_status") in ("WAIT_RETEST","WAIT_ENTRY","OPEN")}


def _retest_close(e,b,raw,reason):
    entry=e["retest_entry"]
    stop=e["stop"]
    exit_price=raw*(1+SLIP)
    risk=stop-entry
    if risk<=0:
        e.update(retest_status="INVALID",reason="INVALID_ENTRY_RISK")
        return
    net=(entry-exit_price)-FEE*(entry+exit_price)
    e.update(retest_status="CLOSED",retest_exit_ms=b["t"]+STEPS[e["frame"]],
             retest_exit=round(exit_price,12),retest_net_r=round(net/risk,6),
             reason=reason)


def _advance_retests(events,market):
    for e in events:
        if e.get("decision")!="SELECTED" or e.get("retest_status") not in (
                "WAIT_RETEST","WAIT_ENTRY","OPEN"):
            continue
        frame=e["frame"]
        step=STEPS[frame]
        candles=market.get((e["symbol"],frame)) or []
        if not candles:
            continue
        future=[b for b in candles if b["t"]>e["last_processed_ms"]]
        if not future:
            if candles[0]["t"]>e["last_processed_ms"]+step:
                e.update(retest_status="UNVERIFIABLE",reason="HISTORY_ROLLED_OUT")
            continue
        for b in future:
            if b["t"]!=e["last_processed_ms"]+step:
                e.update(retest_status="UNVERIFIABLE",reason="NATIVE_CANDLE_GAP")
                break
            e["last_processed_ms"]=b["t"]
            status=e["retest_status"]
            if status=="WAIT_RETEST":
                if b["t"]<e["earliest_future_entry_ms"]:
                    if b["h"]>=e["stop"] or b["l"]<=e["take"]:
                        e.update(retest_status="INVALID",reason="SETUP_TOUCHED_BEFORE_ENTRY")
                        break
                    continue
                e["retest_wait_bars"]+=1
                # During a retest candle there is NO entry; a hit at stop/take
                # invalidates the old bracket even if its close rejects EMA20.
                if b["h"]>=e["stop"] or b["l"]<=e["take"]:
                    e.update(retest_status="INVALID",reason="BRACKET_TOUCHED_DURING_WAIT")
                    break
                if b["h"]>=e["retest_level"] and b["c"]<e["retest_level"]:
                    e["next_entry_ms"]=b["t"]+step
                    e["retest_status"]="WAIT_ENTRY"
                    continue
                if e["retest_wait_bars"]>=RETEST_WAIT_BARS:
                    e.update(retest_status="INVALID",reason="NO_CONFIRMED_RETEST_IN_3_BARS")
                    break
                continue
            if status=="WAIT_ENTRY":
                if b["t"]<e["next_entry_ms"]:
                    continue
                entry=b["o"]*(1-SLIP)
                if not e["take"]<entry<e["stop"]:
                    e.update(retest_status="INVALID",reason="ENTRY_OUTSIDE_FROZEN_BRACKET")
                    break
                e.update(retest_status="OPEN",retest_entry=round(entry,12),
                         retest_entry_ms=b["t"])
            if e["retest_status"]=="OPEN":
                e["retest_bars_held"]+=1
                stop_hit=b["h"]>=e["stop"]
                take_hit=b["l"]<=e["take"]
                if stop_hit:
                    _retest_close(e,b,max(b["o"],e["stop"]),
                                  "BOTH_STOP_FIRST" if take_hit else "STOP")
                    break
                if take_hit:
                    _retest_close(e,b,e["take"],"TAKE")
                    break
                if e["retest_bars_held"]>=HOLDS.get(e["strategy"],12):
                    _retest_close(e,b,b["c"],"TIMEOUT")
                    break


def _is_active(e,arm):
    if e.get("decision")!="SELECTED":
        return False
    if arm=="RETEST_EMA20":
        return e.get("retest_status") in ("WAIT_RETEST","WAIT_ENTRY","OPEN")
    return e.get("raw_status") not in ("closed","invalid","unverifiable")


def _score(events,arm):
    chosen=[e for e in events if e.get("decision")=="SELECTED"]
    closed=[]
    for e in chosen:
        if arm=="RETEST_EMA20":
            if e.get("retest_status")=="CLOSED" and finite(e.get("retest_net_r")):
                closed.append((e["retest_exit_ms"],e["id"],e["retest_net_r"]))
        elif e.get("raw_status")=="closed" and finite(e.get("raw_net_r")):
            closed.append((e.get("raw_exit_ms") or 0,e["id"],e["raw_net_r"]))
    closed.sort()
    total=peak=dd=plus=minus=0.
    wins=0
    for _,_,r in closed:
        total+=r
        wins+=r>0
        plus+=max(r,0)
        minus-=min(r,0)
        peak=max(peak,total)
        dd=max(dd,peak-total)
    n=len(closed)
    selected_status=Counter(
        e.get("retest_status","UNKNOWN") if arm=="RETEST_EMA20"
        else e.get("raw_status","UNKNOWN") for e in chosen)
    return {
        "screened":len(events),
        "selected":len(chosen),
        "closed":n,
        "wins":wins,
        "losses":n-wins,
        "net_r_descriptive_1pct_per_selected_trade":round(total,5),
        "max_closed_drawdown_r":round(dd,5),
        "profit_factor":round(plus/minus,4) if minus else None,
        "active_model_positions":sum(_is_active(e,arm) for e in events),
        "reserved_paper_stop_risk_pct":sum(
            _is_active(e,arm) for e in events),
        "selected_statuses":dict(sorted(selected_status.items())),
        "decision_reasons":dict(sorted(Counter(
            e["decision"] for e in events).items())),
        "sample_status":"REVIEW_ONLY" if n>=MIN_CLOSED else "INSUFFICIENT_SAMPLE",
        "next_ten_closed_at":(n//10+1)*10,
        "closed_model_fill_not_exchange_verified":True,
        "not_additive_with_v2_v3_or_other_arms":True,
    }


def update(state,paper,first_screens,market,books,now_ms):
    """Advance only confirmed native bars; register only fresh first screens."""
    doc=state.setdefault(STATE_KEY,{"version":VERSION,"arms":{}})
    if doc.get("version")!=VERSION:
        raise ValueError("wrong frozen execution hypothesis version")
    arms=doc.setdefault("arms",{})
    by_id={t["id"]:t for t in paper.get("trades",[])
           if isinstance(t,dict) and isinstance(t.get("id"),str)}
    for arm in ARMS:
        events=arms.setdefault(arm,[])
        for e in events:
            raw=by_id.get(e["id"]) or {}
            e["raw_status"]=raw.get("status","MISSING_SOURCE_RESERVED")
            if raw.get("status")=="closed" and finite(raw.get("net_r")):
                e["raw_net_r"]=raw["net_r"]
                e["raw_exit_ms"]=raw.get("exit_ms")
        if arm=="RETEST_EMA20":
            _advance_retests(events,market)
    # first_screen_rows are unselected source candidates. Gate decisions
    # are frozen before any later model fills; never backfill older journal IDs.
    eligible=[]
    for s in first_screens:
        if not isinstance(s,dict) or s.get("strategy") not in MODELS:
            continue
        raw=by_id.get(s.get("id"))
        if not raw or raw.get("status")!="pending" or raw.get("entry_ms") is not None:
            continue
        observed=s.get("screen_observed_ms")
        close=raw.get("signal_open_ms",0)+STEPS.get(raw.get("frame"),0)
        if not (s.get("source")=="BingX" and raw.get("source")=="BingX"
                and raw.get("entry_policy")=="OBSERVED_NEXT_FUTURE_OPEN"
                and s.get("symbol")==raw.get("symbol")
                and s.get("strategy")==raw.get("strategy")
                and s.get("frame")==raw.get("frame")
                and s.get("side")=="SHORT" and raw.get("side")=="SHORT"
                and isinstance(observed,int) and observed<=now_ms
                and isinstance(raw.get("registered_at_ms"),int)
                and isinstance(raw.get("earliest_entry_ms"),int)
                and raw["registered_at_ms"]<=observed<raw["earliest_entry_ms"]
                and close<=observed<close+STEPS.get(raw.get("frame"),1)):
            continue
        features=observations(raw,s,market,books)
        if features is not None:
            eligible.append((s,raw,features))
    eligible.sort(key=lambda x:(x[0]["screen_observed_ms"],x[0]["id"]))
    for arm in ARMS:
        events=arms[arm]
        known={e["id"] for e in events}
        for screen,raw,features in eligible:
            ident=screen["id"]
            if ident in known:
                continue
            reason=gate(arm,features)
            if reason=="PASS":
                active=[e for e in events if _is_active(e,arm)]
                if any(e["symbol"]==raw["symbol"] for e in active):
                    reason="BLOCK_SAME_SYMBOL_RESERVED"
                elif len(active)>=MAX_SLOTS:
                    reason="BLOCK_TOTAL_2PCT_LIMIT"
                elif arm=="CORRELATION_ONE_CLUSTER" and any(
                    abs(e.get("btc_correlation",0))>=.75
                    for e in active
                ) and abs(features["btc_1h_return_correlation"])>=.75:
                    reason="BLOCK_CORRELATED_1PCT_CLUSTER"
            e={
                "id":ident,
                "symbol":raw["symbol"],
                "strategy":raw["strategy"],
                "frame":raw["frame"],
                "side":"SHORT",
                "source":"BingX",
                "decision":"SELECTED" if reason=="PASS" else reason,
                "screen_observed_ms":screen["screen_observed_ms"],
                "signal_close_ms":features["signal_close_ms"],
                "raw_status":raw["status"],
                "risk_pct":1.0 if reason=="PASS" else 0.0,
                "btc_correlation":features["btc_1h_return_correlation"],
                "observation_delay_sec":features["observation_delay_sec"],
                "cost_to_stop_ratio":features["estimated_cost_to_stop_ratio"],
                "24h_change_pct_at_signal":features["24h_change_pct_at_signal"],
                "live_allowed":False,
            }
            if arm=="RETEST_EMA20" and reason=="PASS":
                e.update(retest_status="WAIT_RETEST",
                         retreat_level=features["retreat_level"],
                         retest_level=features["retreat_level"],
                         earliest_future_entry_ms=raw["earliest_entry_ms"],
                         last_processed_ms=raw["signal_open_ms"],
                         stop=raw["stop"],take=raw["take"],
                         retest_entry=None,retest_exit=None,
                         retest_net_r=None,retest_entry_ms=None,
                         retest_exit_ms=None,
                         retest_wait_bars=0,retest_bars_held=0,
                         next_entry_ms=None,reason=None)
            events.append(e)
            known.add(ident)
        if len(events)>MAX_ROWS:
            # NEVER drop live/reserved events; old terminal decisions remain
            # as required for lifetime stats, so flag growth instead.
            doc["audit"]={"status":"SAMPLE_LOG_LARGE_PRESERVED_NO_DELETION",
                          "event_count":len(events)}
    return {
        "version":VERSION,
        "status":"PROSPECTIVE_INDEPENDENT_SHADOW_ONLY",
        "arms":{name:_score(arms[name],name) for name in ARMS},
        "new_eligible_source_observations":len(eligible),
        "research_hypotheses":{
            "RETEST_EMA20":"SHORT: EMA20 reached and native candle closes below EMA20; enter only NEXT future bar open, 3-bar expiry",
            "COST_25PCT_R":"two-way fees plus max(modeled slippage, observed buy+sell sweep) <=25% of stop distance; spread <=10bps and each sweep <=15bps",
            "CRASH_REBREAK":"if previous closed 24h falls >=10%, require closed 1% rebound and new local breakdown",
            "CORRELATION_ONE_CLUSTER":"30 aligned native hourly BTC returns, abs(corr)>=0.75 reserves at most one 1% slot in that cluster",
            "FAST_10MIN":"first signal screen <=10 minutes after close",
        },
        "cap_per_arm_stop_risk_pct":2,
        "unfiltered_control_is_not_frozen_v3":True,
        "different_arms_not_additive":True,
        "no_historical_backfill":True,
        "intra_bar_stop_first":True,
        "retest_ema_not_a_limit_fill_proof":True,
        "no_real_orders":True,
        "no_live_promotions":True,
    }
