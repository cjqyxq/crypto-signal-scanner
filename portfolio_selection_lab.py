"""Five frozen prospective PAPER selection rules run independently on the same signals.

No exchange orders, no private account sizing, no leverage recommendation.
The only purpose is to compare *first-observation* selection gates under the
SAME 1%-per-model-event, max 2%-total, max two simultaneous slots. Rows from
different arms are alternatives, never additive. The original PAPER journal
and the separate V3 portfolio pilot are never altered.
"""
from collections import Counter
from math import isfinite
from decision_council import VERSION as COUNCIL_VERSION

VERSION="PAPER_SELECTION_LAB_V1_FROZEN"
STATE_KEY="paper_selection_lab_v1"
MODELS=("EMA_PULLBACK_SHORT_1H","ROLLING_VWAP_REV_SHORT_15M")
ENTRY_V2_VERSION="V2_FROZEN_PIT"
PER_TRADE_PCT=1.0
TOTAL_CAP_PCT=2.0
MAX_SLOTS=2
# Control + exact, predeclared alternatives. Book signal is NOT fill proof.
ARMS=("FIRST_SEEN","V2_ONLY","V2_BOOK_SCREEN","V2_BOOK_STRICT",
      "QUALITY_4","COUNCIL_V3")


def _finite(x):
    return isinstance(x,(int,float)) and not isinstance(x,bool) and isfinite(x)


def _refresh(events, raw):
    for e in events:
        t=raw.get(e["id"])
        if not t:
            e["raw_status"]="MISSING_SOURCE_RESERVED"
            continue
        e["raw_status"]=t.get("status")
        if t.get("status")=="closed" and _finite(t.get("net_r")):
            e["raw_net_r"]=t["net_r"]
            e["raw_exit_ms"]=t.get("exit_ms")
        elif t.get("status") in ("invalid","unverifiable"):
            e["raw_net_r"]=None


def _gate(s,arm):
    if arm=="FIRST_SEEN":
        return "PASS"
    v2=s.get("entry_v2_shadow") or {}
    if arm in ("V2_ONLY","V2_BOOK_SCREEN","V2_BOOK_STRICT"):
        if v2.get("rule_version")!=ENTRY_V2_VERSION or v2.get("status")!="PASS_SHADOW":
            return "FILTER_V2_NOT_CONFIRMED"
        if arm in ("V2_BOOK_SCREEN","V2_BOOK_STRICT"):
            if s.get("execution")!="CURRENT_SNAPSHOT_PASS_NOT_EXECUTION_PROOF":
                return "FILTER_PUBLIC_BOOK_MISSING_OR_WEAK"
        if arm=="V2_BOOK_STRICT":
            council=s.get("six_role_council") or {}
            review=council.get("skeptic") or {}
            objections=review.get("three_independent_objections") or []
            liquidity=next((x.get("finding") for x in objections
                            if isinstance(x,dict) and x.get("check")=="LIQUIDITY_AND_FILL"),None)
            if council.get("version")!=COUNCIL_VERSION or liquidity!="PUBLIC_SNAPSHOT_ACCEPTABLE_NOT_FILL_PROOF":
                return "FILTER_STRICT_SWEEP_COST_OR_BOOK_UNVERIFIED"
        return "PASS"
    if arm=="QUALITY_4":
        return "PASS" if s.get("quality_checks_passed")==4 else "FILTER_QUALITY_BELOW_4"
    if arm=="COUNCIL_V3":
        c=s.get("six_role_council") or {}
        return ("PASS" if c.get("version")==COUNCIL_VERSION
                and c.get("status")=="PAPER_PASS"
                else "FILTER_COUNCIL_V3_NOT_PASS")
    raise ValueError("unknown frozen arm")


def _active(record):
    return record.get("raw_status") not in ("closed","invalid","unverifiable")


def _summary(events, added):
    selected=[e for e in events if e["decision"]=="SELECTED"]
    closed=sorted((e for e in selected if e.get("raw_status")=="closed" and
                   _finite(e.get("raw_net_r"))),
                  key=lambda x:(x.get("raw_exit_ms") or 0,x["id"]))
    wins=sum(e["raw_net_r"]>0 for e in closed)
    plus=sum(e["raw_net_r"] for e in closed if e["raw_net_r"]>0)
    minus=-sum(e["raw_net_r"] for e in closed if e["raw_net_r"]<0)
    eq=peak=drawdown=0.0
    for e in closed:
        eq+=e["raw_net_r"]*PER_TRADE_PCT
        peak=max(eq,peak)
        drawdown=max(drawdown,peak-eq)
    missed=[e for e in events if e["decision"]!="SELECTED"
            and e.get("raw_status")=="closed" and _finite(e.get("raw_net_r"))]
    risk=sum(PER_TRADE_PCT for e in selected if _active(e))
    return {
        "screened":len(events),"selected":len(selected),
        "closed":len(closed),"wins":wins,
        "win_rate_pct":round(100*wins/len(closed),2) if closed else None,
        "net_r_selected":round(sum(e["raw_net_r"] for e in closed),5),
        "mean_net_r_selected":round(sum(e["raw_net_r"] for e in closed)/len(closed),5)
                            if closed else None,
        "profit_factor":round(plus/minus,4) if minus else None,
        "profit_factor_note":"UNDEFINED_ZERO_LOSSES" if closed and not minus
                           else "UNDEFINED_NO_CLOSED" if not closed else None,
        "fixed_reference_pct_net_model":round(eq,5),
        "max_closed_dd_pct_fixed_reference":round(drawdown,5),
        "active_selected":sum(_active(e) for e in selected),
        "active_reserved_risk_pct":round(risk,4),
        "unsettled_selected":len(selected)-len(closed),
        "new_selected_count":added,
        "decisions_by_reason":dict(sorted(Counter(e["decision"] for e in events).items())),
        "rejected_but_won":sum(e["raw_net_r"]>0 for e in missed),
        "rejected_closed":len(missed),
        "rejected_net_r_opportunity_cost":round(sum(e["raw_net_r"] for e in missed),5),
        "newly_labeled_no_past_backfill":True,
        "is_real_portfolio_result":False}


def update(state,paper,first_screen_rows,observed_ms, *, archive_council=False, council_paper=None, arm_names=ARMS):
    """One non-retroactive observation per candidate; state is append-only.

    Only records registered in the original raw PAPER journal and not yet
    virtually entered qualify. Future raw exits are checked on later scans.
    """
    if not isinstance(state,dict) or not isinstance(paper,dict):
        raise ValueError("bad lab inputs")
    doc=state.setdefault(STATE_KEY,{"version":VERSION,"arms":{}})
    if doc.get("version")!=VERSION:
        raise ValueError("frozen selection lab version mismatch")
    arms=doc.setdefault("arms",{})
    raw={t.get("id"):t for t in paper.get("trades",[])
         if isinstance(t,dict) and isinstance(t.get("id"),str)}
    valid=[]
    unverified=0
    for s in first_screen_rows:
        if not isinstance(s,dict) or s.get("strategy") not in MODELS:
            continue
        ident=s.get("id");source=raw.get(ident)
        when=s.get("screen_observed_ms")
        if (not source or s.get("source")!="BingX"
                or source.get("source")!="BingX"
                or source.get("strategy")!=s.get("strategy")
                or source.get("symbol")!=s.get("symbol")
                or source.get("entry_policy")!="OBSERVED_NEXT_FUTURE_OPEN"
                or not isinstance(when,int) or not isinstance(observed_ms,int)
                or when>observed_ms
                or not isinstance(source.get("registered_at_ms"),int)
                or not isinstance(source.get("earliest_entry_ms"),int)
                or not source["registered_at_ms"]<=when<source["earliest_entry_ms"]
                or source.get("status")!="pending" or source.get("entry_ms") is not None):
            unverified+=1
            continue
        valid.append((s,source))
    # No hindsight sorting by modeled results or future exits.
    valid.sort(key=lambda x:(x[0]["screen_observed_ms"],x[0]["id"]))
    report={}
    for arm in arm_names:
        if arm == 'COUNCIL_V3' and council_paper is not None:
            raw = {row['id']:row for row in council_paper['trades']}
            arm_valid = [(screen,raw[source['id']]) for screen,source in valid]
        else:
            raw = {row['id']:row for row in paper['trades']}
            arm_valid = valid
        arm_state=arms.setdefault(arm,{"events":[]})
        events=arm_state.setdefault("events",[])
        _refresh(events,raw)
        known={x["id"] for x in events}
        added=0
        for s,src in arm_valid:
            if archive_council and arm=="COUNCIL_V3":
                continue
            ident=s["id"]
            if ident in known:
                continue
            decision=_gate(s,arm)
            if decision=="PASS":
                active=[x for x in events if x.get("decision")=="SELECTED" and _active(x)]
                if any(x["symbol"]==src["symbol"] for x in active):
                    decision="BLOCK_SAME_SYMBOL"
                elif len(active)>=MAX_SLOTS:
                    decision="BLOCK_TOTAL_2PCT_CAP"
                else:
                    decision="SELECTED"
                    added+=1
            event={"id":ident,"strategy":src["strategy"],
                   "symbol":src["symbol"],"screen_observed_ms":s["screen_observed_ms"],
                   "earliest_future_entry_ms":src["earliest_entry_ms"],
                   "decision":decision,"raw_status":src["status"],
                   "risk_pct":PER_TRADE_PCT if decision=="SELECTED" else 0.,
                   "real_order_submitted":False}
            events.append(event);known.add(ident)
        _refresh(events,raw)
        report[arm]=_summary(events,added)
        if archive_council and arm=="COUNCIL_V3":
            report[arm]['new_entries_route']='directional_paper_portfolio_v1'
            report[arm]['historical_cohort_only']=True
    return {
        "version":VERSION,"status":"FROZEN_FORWARD_1PCT_PER_SLOT_PAPER_COMPARISON",
        "first_observation_candidates_eligible_this_scan":len(valid),
        "ineligible_preentry_or_unverified_this_scan":unverified,
        "models":list(MODELS),"arms":report,
        "per_trade_risk_pct":PER_TRADE_PCT,
        "max_aggregate_reserved_risk_pct":TOTAL_CAP_PCT,
        "max_slots":MAX_SLOTS,
        "rank_within_same_observation":"first_screen_time_then_lexical_ID_NO_OUTCOME",
        "historic_figures_not_included":True,
        "strict_book_requires_FROZEN_V3_council_liquidity_check":True,
        "not_yet_independent_out_of_sample_results":True,
        "raw_paper_journal_not_modified":True,
        "results_not_additive_across_arms":True,
        "real_equity_and_position_exposure_unknown":True,
        "live_orders_enabled":False}
