"""Non-destructive active-only PAPER scoreboard; original journals never reset.

The fresh cohort is reset in *reporting* only, from the first successfully
deployed all-model quarantine + BTC regime baseline. The exact as-of cutoff
is frozen. Historical performance of disabled models remains auditable.
Independent overlapping PAPER models are NOT an executable portfolio.
"""
from collections import defaultdict
from datetime import datetime, timezone
from math import isfinite
from strategy_quarantine import (DISABLED, QUARANTINED, PAUSED, SPECIAL_PAUSED,
                                 VERSION as QUARANTINE_VERSION)

VERSION = "ACTIVE_PAPER_SCOREBOARD_V1_FROZEN"
# Completed read-only scan before new clean-cohort display was authorized.
# All new registrations after this instant count; earlier ones never backfill.
EPOCH_UTC = "2026-11-19T22:05:10Z"
EPOCH_MS = int(datetime.fromisoformat(
    EPOCH_UTC.replace("Z", "+00:00")).timestamp()*1000)
ENTRY_POLICY = "OBSERVED_NEXT_FUTURE_OPEN"


def _valid_closed(t):
    v=t.get("net_r")
    return t.get("status")=="closed" and isinstance(v,(int,float)) and (
        not isinstance(v,bool)) and isfinite(v)


def _stat(rows):
    """Count actual observed registrations, not signals inferred later."""
    rows=list(rows)
    completed=sorted((t for t in rows if _valid_closed(t)),
                     key=lambda t:(t.get("exit_ms") or 0,t.get("id","")))
    count=len(completed)
    win=sum(t["net_r"]>0 for t in completed)
    pos=sum(t["net_r"] for t in completed if t["net_r"]>0)
    neg=-sum(t["net_r"] for t in completed if t["net_r"]<0)
    equity=peak=dd=0.
    for t in completed:
        equity+=t["net_r"]
        peak=max(peak,equity)
        dd=max(dd,peak-equity)
    return {
        "registered":len(rows), "closed":count, "wins":win,
        "losses":sum(t["net_r"]<0 for t in completed),
        "win_rate_pct":round(100*win/count,2) if count else None,
        "net_r":round(equity,5), "mean_net_r":round(equity/count,5) if count else None,
        "profit_factor":round(pos/neg,4) if neg else None,
        "profit_factor_note":("UNDEFINED_NO_LOSING_TRADES" if count and not neg
                              else "UNDEFINED_NO_CLOSED_TRADES" if not count else None),
        "max_closed_dd_r":round(dd,5),
        "open":sum(t.get("status")=="open" for t in rows),
        "pending":sum(t.get("status")=="pending" for t in rows),
        "invalid":sum(t.get("status")=="invalid" for t in rows),
        "unverifiable":sum(t.get("status")=="unverifiable" for t in rows),
        "uncertain_result_count":sum(t.get("status")=="closed" and
                                      not _valid_closed(t) for t in rows),
    }


def _group(rows, include_empties=()):
    d=defaultdict(list)
    for t in rows:
        d[t.get("strategy")].append(t)
    for name in include_empties:
        d.setdefault(name,[])
    return {name:_stat(d[name]) for name in sorted(d) if isinstance(name,str)}


def _totals(rows):
    # Descriptive count across model events, not portfolio risk or return.
    return _stat(rows)


def build(paper_journal, enabled_models):
    """New-vs-historical vs archived figures, never modifies input journal."""
    trades=paper_journal.get("trades",[])
    if not isinstance(trades,list):
        raise ValueError("invalid PAPER journal")
    enabled=set(enabled_models)-set(DISABLED)
    active=[t for t in trades if t.get("strategy") in enabled]
    removed=[t for t in trades if t.get("strategy") in DISABLED]
    other=[t for t in trades if t.get("strategy") not in enabled
           and t.get("strategy") not in DISABLED]
    # Historical charts are prospective only. Legacy fills do not become
    # "verified" just because a model or trade ended up in another category.
    observed=lambda t:(t.get("entry_policy")==ENTRY_POLICY and
                       isinstance(t.get("registered_at_ms"),int))
    active_verified=[t for t in active if observed(t)]
    removed_verified=[t for t in removed if observed(t)]
    fresh=[t for t in active_verified if t["registered_at_ms"]>=EPOCH_MS]
    prior=[t for t in active_verified if t["registered_at_ms"]<EPOCH_MS]
    removed_q=[t for t in removed_verified if t.get("strategy") in QUARANTINED]
    removed_p=[t for t in removed_verified if t.get("strategy") in PAUSED or
               t.get("strategy") in SPECIAL_PAUSED]
    new=_group(fresh, enabled)
    return {
        "version":VERSION, "cutoff_utc":EPOCH_UTC,
        "start_inclusive_ms":EPOCH_MS, "source":"paper_log.json",
        "status":"FRESH_ACTIVE_RESEARCH_COHORT_ONLY",
        "fresh_active":{"by_strategy":new,"totals_descriptive_not_portfolio":_totals(fresh),
                        "models_total":len(enabled),
                        "models_with_closed":sum(v["closed"]>0 for v in new.values())},
        "active_prior_reference":{
            "by_strategy":_group(prior,enabled),
            "totals_descriptive_not_portfolio":_totals(prior),
            "historical_results_not_backfilled":True},
        "disabled_archive":{
            "quarantined_by_strategy":_group(removed_q, QUARANTINED),
            "paused_by_strategy":_group(removed_p, set(PAUSED)|set(SPECIAL_PAUSED)),
            "totals_descriptive_not_portfolio":_totals(removed_verified),
            "quarantine_policy_version":QUARANTINE_VERSION,
            "excluded_from_new_performance":True,
            "existing_open_and_pending_still_settle":True},
        "legacy_or_unscoped":{
            "historical_unverified_entry_records":sum(
                t.get("entry_policy")!=ENTRY_POLICY for t in trades),
            "other_strategy_records":len(other),
            "unverified_recorded_at_count":sum(
                t.get("entry_policy")==ENTRY_POLICY and
                not isinstance(t.get("registered_at_ms"),int) for t in trades)},
        "research_notice":"Summed R across overlapping model events is NOT portfolio profit",
        "never_erase_old_paper":True,
        "top_trader_and_trap_are_separate_journals":True,
        "real_trading_unchanged":True,"live_enabled":False,
        "min_closed_per_strategy_for_initial_review":30,
        "automatic_real_promotion":False,
    }
