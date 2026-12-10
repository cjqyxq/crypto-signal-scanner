"""Prospective PAPER intelligence cohort tracking, observational only.

Tags only newly registered PAPER IDs; no retroactive enrichment or trading decisions.
A source status is availability, not a bullish/bearish signal or proof of alpha.
"""
from math import isfinite

def update_cohorts(ledger, newly_registered, journal, observation, observed_utc):
    ledger=ledger if isinstance(ledger,dict) else {}
    rows=ledger.get("records",[])
    if not isinstance(rows,list): rows=[]
    known={r.get("id") for r in rows if isinstance(r,dict)}
    statuses=observation.get("source_statuses",{}) if isinstance(observation,dict) else {}
    valid=observation.get("status")=="OBSERVATIONAL_ONLY" and isinstance(statuses,dict)
    tagged=0
    for t in newly_registered:
        ident=t.get("id")
        if not isinstance(ident,str) or ident in known:continue
        rows.append({"id":ident,"strategy":t.get("strategy"),"symbol":t.get("symbol"),
                     "first_observed_utc":observed_utc,
                     "cohort":"SOURCES_AVAILABLE" if valid and all(
                        statuses.get(x) not in (None,"UNKNOWN") and
                        not any(bad in statuses[x] for bad in ("UNAVAILABLE","FAIL_CLOSED","NOT_CONFIGURED"))
                        for x in ("news","bitcoin","ethereum","solana"))
                        else "SOURCES_INCOMPLETE",
                     "source_statuses":statuses if valid else {},
                     "source_snapshot_utc":observation.get("observed_at_utc") if valid else None,
                     "source_only_not_directional":True})
        known.add(ident);tagged+=1
    trades={t.get("id"):t for t in journal.get("trades",[]) if isinstance(t,dict)}
    groups={}
    for r in rows:
        if not isinstance(r,dict):continue
        trade=trades.get(r.get("id"),{})
        if trade.get("status")!="closed":continue
        if trade.get("entry_policy")!="OBSERVED_NEXT_FUTURE_OPEN":continue
        net=trade.get("net_r")
        if not isinstance(net,(int,float)) or not isfinite(net):continue
        g=groups.setdefault(r["cohort"],[])
        g.append(float(net))
    stats={}
    for name,values in groups.items():
        pos=sum(v for v in values if v>0)
        neg=-sum(v for v in values if v<0)
        stats[name]={"closed":len(values),"net_r":round(sum(values),5),
                     "mean_r":round(sum(values)/len(values),5),
                     "profit_factor":round(pos/neg,4) if neg else None}
    report={"status":"PROSPECTIVE_OBSERVATIONAL_BASELINE_ONLY",
            "tagged_this_scan":tagged,"total_tagged":len(rows),
            "closed_cohorts":stats,"minimum_closed_per_cohort":30,
            "causal_news_or_whale_alpha_proven":False,
            "news_whale_trade_filter_enabled":False,
            "warning":"Source availability cohorts are NOT news/whale direction filters; no performance uplift can be claimed."}
    return {"schema_version":1,"records":rows[-20000:]},report
