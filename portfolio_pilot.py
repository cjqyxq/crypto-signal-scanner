"""Forward-only capacity-limited research portfolio for existing BingX PAPER signals.

Allocate ONLY on the FIRST contemporaneous council V3 PASS, after the raw
PAPER registration but before its earliest allowed future entry. Existing raw
model trades remain unmodified. NO trades, orders, credentials or LIVE sizing.

This is a separate shadow portfolio, not actual funding exposure. Its returns
are an illustrative fixed-reference-percent sum of underlying raw PAPER R,
never a funded account statement.
"""
from math import isfinite
from decision_council import VERSION as COUNCIL_VERSION

VERSION="PAPER_PORTFOLIO_CAP_1PCT_2PCT_TOTAL_V1_FROZEN"
STATE_KEY="paper_portfolio_pilot_v1"
NORMAL_PCT=1.
MAX_PCT=2.
MODEL_PRIORITY=("EMA_PULLBACK_SHORT_1H","ROLLING_VWAP_REV_SHORT_15M")
TERMINAL=("closed","invalid","unverifiable")


def _finite(x):
    return isinstance(x,(int,float)) and not isinstance(x,bool) and isfinite(x)


def _refresh_rows(rows,paper):
    raw={z.get("id"):z for z in paper.get("trades",[])
         if isinstance(z,dict) and isinstance(z.get("id"),str)}
    for row in rows:
        item=raw.get(row["id"])
        if not item:
            row["raw_status"]="MISSING_SOURCE_RESERVED_UNTIL_REVIEW"
            continue
        status=item.get("status")
        row["raw_status"]=status
        if status=="closed" and _finite(item.get("net_r")):
            row["raw_net_r"]=item["net_r"]
            row["modeled_pnl_pct_of_fixed_reference"]=round(
                item["net_r"]*row["risk_pct"],6)
            row["raw_exit_ms"]=item.get("exit_ms")
        elif status in ("invalid","unverifiable"):
            row["raw_net_r"]=None
            row["modeled_pnl_pct_of_fixed_reference"]=None
            # A selected signal that never obtained a valid modeled fill is
            # NOT a closed trade. Preserve the reason for prospective audits.
            row["raw_invalid_reason"]=str(item.get("reason") or "UNSPECIFIED")[:90]
            row["raw_exit_ms"]=item.get("exit_ms")
    return raw


def _active(row):
    return row.get("raw_status") not in TERMINAL


def _report(rows,new_selected,rejected):
    active=[r for r in rows if _active(r)]
    closed=sorted((r for r in rows
                   if r.get("raw_status")=="closed"
                   and _finite(r.get("modeled_pnl_pct_of_fixed_reference"))),
                  key=lambda r:(r.get("raw_exit_ms") or 0,r["id"]))
    eq=peak=dd=0.
    for r in closed:
        eq+=r["modeled_pnl_pct_of_fixed_reference"]
        peak=max(peak,eq);dd=max(dd,peak-eq)
    risks=[x["risk_pct"] for x in active]
    invalid=[r for r in rows if r.get("raw_status")=="invalid"]
    unverifiable=[r for r in rows if r.get("raw_status")=="unverifiable"]
    # Statuses are disjoint: not every "selected" PAPER setup ever filled.
    active_pending=sum(r.get("raw_status")=="pending" for r in active)
    active_open=sum(r.get("raw_status")=="open" for r in active)
    return {
        "version":VERSION,"status":"PROSPECTIVE_SHADOW_ONLY_NOT_EXECUTABLE",
        "models_allowed":list(MODEL_PRIORITY),
        "single_position_normal_risk_pct":NORMAL_PCT,
        "conditional_single_position_ceiling_pct":MAX_PCT,
        "total_simultaneous_stop_budget_pct":MAX_PCT,
        "active_model_positions":len(active),
        "active_reserved_stop_risk_pct":round(sum(risks),4),
        "active_symbols":sorted({r["symbol"] for r in active}),
        "new_selected":new_selected,
        "new_rejected_by_reason":rejected,
        "total_selected":len(rows),
        "closed":len(closed),
        "invalid_without_entry":len(invalid),
        "unverifiable_without_proven_fill":len(unverifiable),
        "active_pending":active_pending,
        "active_open":active_open,
        "selected_without_valid_close":len(rows)-len(closed),
        "invalid_entries_recent":[{
            "symbol":r.get("symbol"),
            "strategy":r.get("strategy"),
            "reason":r.get("raw_invalid_reason") or "UNSPECIFIED",
            "paper_fill_confirmed":False,
        } for r in invalid[-5:]],
        "closed_trade_sample_target":30,
        "invalid_or_unverifiable_not_counted_towards_target":True,
        "wins":sum(r["raw_net_r"]>0 for r in closed),
        "sum_raw_r_descriptive":round(sum(r["raw_net_r"] for r in closed),5),
        "fixed_reference_pct_pnl_descriptive":round(eq,5),
        "max_closed_drawdown_fixed_reference_pct":round(dd,5),
        "model_fills_not_verified":True,
        "all_historical_events_prior_to_V3_excluded":True,
        "other_model_trades_not_portfolio_exposures":True,
        "correlated_coin_moves_can_breach_stops":True,
        "capital_and_real_BingX_positions_not_verified":True,
        "risk_pct_not_automatically_compounded":True,
        "live_orders_enabled":False}


def update(state,paper,screen_rows,now_ms):
    """Mutates only distinct persisted shadow state, never paper or screens.

    Caller provides solely newly screened and registered candidates. In
    production, their first observation time is frozen before known fills.
    """
    p=state.setdefault(STATE_KEY,{"version":VERSION,"selected":[]})
    if p.get("version")!=VERSION:
        raise ValueError("frozen shadow portfolio version changed")
    rows=p.setdefault("selected",[])
    raw=_refresh_rows(rows,paper)
    known={r["id"] for r in rows}
    rejected={}
    new_selected=[]
    def reject(reason):
        rejected[reason]=rejected.get(reason,0)+1
    valid=[]
    for s in screen_rows:
        if not isinstance(s,dict):
            continue
        ident=s.get("id")
        if ident in known:
            continue
        label=s.get("six_role_council") or {}
        if s.get("strategy") not in MODEL_PRIORITY:
            continue
        if label.get("version")!=COUNCIL_VERSION or label.get("status")!="PAPER_PASS":
            reject("NOT_FROZEN_V3_COUNCIL_PASS")
            continue
        src=raw.get(ident)
        observed=s.get("screen_observed_ms")
        if (not src or not isinstance(observed,int) or
                not isinstance(now_ms,int) or observed>now_ms or
                not isinstance(src.get("registered_at_ms"),int) or
                not isinstance(src.get("earliest_entry_ms"),int) or
                not src["registered_at_ms"]<=observed<src["earliest_entry_ms"] or
                src.get("status")!="pending" or src.get("entry_ms") is not None or
                src.get("source")!="BingX" or
                src.get("strategy")!=s.get("strategy") or
                src.get("symbol")!=s.get("symbol")):
            reject("REGISTRATION_NOT_PRE_FUTURE_ENTRY")
            continue
        valid.append((s,src))
    valid.sort(key=lambda z:(
        MODEL_PRIORITY.index(z[0]["strategy"]),
        -z[0].get("quality_checks_passed",0),
        z[0]["id"]))
    for s,src in valid:
        active=[r for r in rows if _active(r)]
        current=sum(r["risk_pct"] for r in active)
        if any(r["symbol"]==src["symbol"] for r in active):
            reject("SAME_SYMBOL_ALREADY_RESERVED");continue
        if MAX_PCT-current<NORMAL_PCT-.000001:
            reject("TOTAL_2PCT_STOP_BUDGET_EXHAUSTED");continue
        enhanced=s["six_role_council"].get("risk_manager",{}).get("risk_tier")=="ENHANCED_2PCT_PAPER"
        pct=MAX_PCT if enhanced and current==0 else NORMAL_PCT
        if current+pct>MAX_PCT+.000001:
            pct=NORMAL_PCT
        if current+pct>MAX_PCT+.000001:
            reject("TOTAL_2PCT_STOP_BUDGET_EXHAUSTED");continue
        entry={"id":s["id"],"strategy":src["strategy"],
               "symbol":src["symbol"],"side":src["side"],
               "signal_open_ms":src["signal_open_ms"],
               "selected_at_ms":s["screen_observed_ms"],
               "risk_pct":pct,"raw_status":"pending",
               "source_council_version":COUNCIL_VERSION,
               "real_order_submitted":False}
        rows.append(entry);known.add(entry["id"])
        new_selected.append({"id":entry["id"],"risk_pct":pct,
                             "symbol":entry["symbol"],"strategy":entry["strategy"]})
    _refresh_rows(rows,paper)
    out=_report(rows,new_selected,rejected)
    return out
