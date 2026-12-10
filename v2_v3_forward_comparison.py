"""Prospective paired V2/V3 shadow comparison; never a live trading gate."""
from collections import Counter
from math import isfinite

KEY="v2_v3_forward_comparison_v1"
VERSION="V2_V3_PAIRED_FORWARD_V1"
TARGETS={"EMA_PULLBACK_SHORT_1H","BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H",
         "BOUNCE_RESISTANCE_CONFIRMED_PROXY_SHORT_1H"}
ARMS=("ALL_ELIGIBLE","V2_PASS","V3_PASS","BOTH_PASS")

def _ok_r(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and isfinite(value)

def update(state,paper,first_screen_rows):
    """Record immutable decisions before virtual entry, settle only later from raw PAPER."""
    doc=state.setdefault(KEY,{"version":VERSION,"events":[]})
    if doc.get("version")!=VERSION:raise ValueError("frozen V2/V3 version mismatch")
    events=doc["events"]
    raw={x.get("id"):x for x in paper.get("trades",[])
         if isinstance(x,dict) and isinstance(x.get("id"),str)}
    known={x["id"] for x in events}
    added=0
    for s in first_screen_rows:
        ident=s.get("id")
        r=raw.get(ident)
        if ident in known or s.get("strategy") not in TARGETS or not r:continue
        observed=s.get("screen_observed_ms")
        if (s.get("source")!="BingX" or r.get("source")!="BingX"
            or r.get("entry_policy")!="OBSERVED_NEXT_FUTURE_OPEN"
            or not isinstance(observed,int)
            or not isinstance(r.get("registered_at_ms"),int)
            or not isinstance(r.get("earliest_entry_ms"),int)
            or not r["registered_at_ms"]<=observed<r["earliest_entry_ms"]
            or r.get("entry_ms") is not None or r.get("status")!="pending"):
            continue
        v2=s.get("entry_v2_shadow") or {}
        v3=s.get("weak_entry_v3_shadow") or {}
        if v2.get("rule_version")!="V2_FROZEN_PIT" or v3.get("version")!="WEAK_ENTRY_V3_SHADOW_PIT":
            continue
        events.append({"id":ident,"strategy":s["strategy"],"symbol":s["symbol"],
                       "observed_ms":observed,"v2":v2.get("status"),
                       "v3":v3.get("status"),"v3_reasons":v3.get("reasons",[]),
                       "raw_status":"pending","raw_net_r":None})
        known.add(ident);added+=1
    for e in events:
        r=raw.get(e["id"])
        if not r:continue
        e["raw_status"]=r.get("status")
        e["raw_net_r"]=r.get("net_r") if r.get("status")=="closed" and _ok_r(r.get("net_r")) else None
    def selected(e,arm):
        return (arm=="ALL_ELIGIBLE" or
                (arm=="V2_PASS" and e["v2"]=="PASS_SHADOW") or
                (arm=="V3_PASS" and e["v3"]=="PASS_SHADOW_V3") or
                (arm=="BOTH_PASS" and e["v2"]=="PASS_SHADOW" and e["v3"]=="PASS_SHADOW_V3"))
    arms={}
    for arm in ARMS:
        subset=[e for e in events if selected(e,arm)]
        closed=[e for e in subset if _ok_r(e.get("raw_net_r"))]
        wins=[e for e in closed if e["raw_net_r"]>0]
        losses=[e for e in closed if e["raw_net_r"]<0]
        gross_profit=sum(e["raw_net_r"] for e in wins)
        gross_loss=-sum(e["raw_net_r"] for e in losses)
        rejected=[e for e in events if not selected(e,arm) and _ok_r(e.get("raw_net_r"))]
        arms[arm]={"selected":len(subset),"closed":len(closed),
                   "win_rate_pct":round(100*len(wins)/len(closed),2) if closed else None,
                   "net_r":round(sum(e["raw_net_r"] for e in closed),5),
                   "profit_factor":round(gross_profit/gross_loss,4) if gross_loss else None,
                   "rejected_closed":len(rejected),
                   "rejected_winners":sum(e["raw_net_r"]>0 for e in rejected),
                   "rejected_net_r":round(sum(e["raw_net_r"] for e in rejected),5)}
    return {"version":VERSION,"status":"PROSPECTIVE_PAIRED_SHADOW_NOT_LIVE",
            "newly_tagged":added,"total_tagged":len(events),
            "v2_counts":dict(Counter(e["v2"] for e in events)),
            "v3_counts":dict(Counter(e["v3"] for e in events)),
            "v3_rejection_reasons":dict(Counter(reason for e in events for reason in e["v3_reasons"])),
            "arms":arms,"minimum_closed_per_arm_for_preliminary_review":30,
            "no_retroactive_backfill":True,"same_raw_trade_outcomes_for_all_arms":True,
            "not_independent_portfolio_returns":True,"real_orders_enabled":False}
