"""Continuous, read-only research checkpoints for frozen PAPER cohorts.

V2/V3 records are joined by prospective IDs to their original raw PAPER
registrations. Report historical model stress separately; never backfill a
modern selection rule onto earlier historical outcomes or promote to LIVE.
No exchange calls, no additional orders, no strategy-gate changes.
"""
from math import isfinite
from active_paper_scoreboard import EPOCH_MS
from portfolio_pilot import STATE_KEY as PILOT_KEY
from portfolio_selection_lab import ARMS, STATE_KEY as LAB_KEY

VERSION = "RESEARCH_CHECKPOINTS_V1_PAPER_ONLY"
REVIEW_STEP = 10
FIRST_DECISION_SAMPLE = 30
HISTORICAL_REVIEW_MODELS = (
    "EMA_PULLBACK_SHORT_1H",
    "ROLLING_VWAP_REV_SHORT_15M",
    "BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H",
)


def _finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x)


def _closed(events, paper_by_id, selected_only=False):
    out = []
    seen = set()
    for e in events:
        if not isinstance(e, dict):
            continue
        if selected_only and e.get("decision") != "SELECTED":
            continue
        ident = e.get("id")
        if ident in seen or not isinstance(ident, str):
            continue
        seen.add(ident)
        trade = paper_by_id.get(ident)
        if not trade or trade.get("status") != "closed" or not _finite(trade.get("net_r")):
            continue
        if trade.get("entry_policy") != "OBSERVED_NEXT_FUTURE_OPEN":
            continue
        if not isinstance(trade.get("registered_at_ms"), int) or not isinstance(
                trade.get("earliest_entry_ms"), int):
            continue
        selected_at = e.get("selected_at_ms", e.get("screen_observed_ms"))
        if not isinstance(selected_at, int) or not (
                trade["registered_at_ms"] <= selected_at < trade["earliest_entry_ms"]):
            continue
        if not isinstance(trade.get("entry_ms"), int) or (
                trade["entry_ms"] < trade["earliest_entry_ms"]):
            continue
        if not isinstance(trade.get("exit_ms"), int) or (
                trade["exit_ms"] < trade["entry_ms"]):
            continue
        out.append((trade, float(e.get("risk_pct", 1.0))))
    out.sort(key=lambda z: (z[0]["exit_ms"], z[0]["id"]))
    return out


def _stat(records):
    net = wins = losses = 0
    positive = negative = 0.0
    running = peak = dd = 0.0
    for trade, risk_pct in records:
        value = trade["net_r"] * risk_pct
        net += value
        wins += value > 0
        losses += value < 0
        positive += max(value, 0)
        negative -= min(value, 0)
        running += value
        peak = max(peak, running)
        dd = max(dd, peak-running)
    n = len(records)
    return {
        "closed": n,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round(100*wins/n, 2) if n else None,
        "sum_raw_r": round(sum(x[0]["net_r"] for x in records), 5),
        "fixed_reference_pct_net_model": round(net, 5),
        "max_closed_drawdown_pct_fixed_reference": round(dd, 5),
        "profit_factor": round(positive/negative, 4) if negative else None,
        "profit_factor_note": "NO_LOSING_CLOSES" if n and not negative else (
            "NO_CLOSED_TRADES" if not n else None),
    }


def _checkpoints(records):
    count = len(records)
    points = [
        {"at_closed": k, **_stat(records[:k])}
        for k in range(REVIEW_STEP, count+1, REVIEW_STEP)
    ]
    return {
        "next_checkpoint_at_closed": (count//REVIEW_STEP+1)*REVIEW_STEP,
        "remaining_until_next_checkpoint": REVIEW_STEP-count % REVIEW_STEP,
        "completed_checkpoints": points,
        "sample_gate": ("REVIEW_ONLY_NEVER_AUTO_LIVE"
                        if count >= FIRST_DECISION_SAMPLE
                        else "INSUFFICIENT_FOR_30_TRADE_REVIEW"),
    }


def _extra_cost_stress(records):
    """Extra symmetric bps EACH SIDE above raw already-modeled fees/slippage.

    Requires stop and modeled entry; unavailable distances -> no full-cohort
    stress claim.  Does not model gap risk, funding, correlated exposure.
    """
    amounts = {15: 0.0, 50: 0.0}
    valid = 0
    for trade, risk_pct in records:
        entry = trade.get("entry")
        stop = trade.get("stop")
        if not (_finite(entry) and _finite(stop) and entry > 0
                and abs(stop-entry) > entry*1e-7):
            continue
        valid += 1
        risk_distance_pct = abs(stop-entry)/entry
        for bps in amounts:
            amounts[bps] += risk_pct*(
                trade["net_r"] - 2*(bps/10000)/risk_distance_pct)
    return {
        "status": ("AVAILABLE_MODEL_ONLY" if valid == len(records) and valid > 0
                   else "INCOMPLETE_ENTRY_OR_STOP_DATA"),
        "valid_closed": valid,
        "total_closed": len(records),
        "additional_bps_each_side": [15, 50],
        "fixed_reference_pct_net_if_extra_15bps_each_side": (
            round(amounts[15], 5) if valid == len(records) and valid > 0 else None),
        "fixed_reference_pct_net_if_extra_50bps_each_side": (
            round(amounts[50], 5) if valid == len(records) and valid > 0 else None),
        "already_includes_raw_paper_assumptions": True,
        "not_verified_exchange_fills": True,
    }


def _arm_report(events, paper_by_id, selected_only=False):
    records = _closed(events, paper_by_id, selected_only)
    statuses = {}
    for e in events:
        if not isinstance(e, dict):
            continue
        if selected_only and e.get("decision") != "SELECTED":
            continue
        trade = paper_by_id.get(e.get("id")) or {}
        status = trade.get("status", "missing")
        statuses[status] = statuses.get(status, 0)+1
    return {
        **_stat(records),
        **_checkpoints(records),
        "selected_status_counts": dict(sorted(statuses.items())),
        "cost_stress": _extra_cost_stress(records),
        "historical_results_not_backfilled_as_V2_V3": True,
    }


def _fresh_rows(trades, model=None):
    return [
        t for t in trades if isinstance(t, dict)
        and (model is None or t.get("strategy") == model)
        and t.get("entry_policy") == "OBSERVED_NEXT_FUTURE_OPEN"
        and isinstance(t.get("registered_at_ms"), int)
        and t["registered_at_ms"] >= EPOCH_MS
    ]


def _historical_stress(alpha_lab):
    raw = ((alpha_lab or {}).get("execution_delay_and_costs") or {})
    by_model = raw.get("by_model") or {}
    return {
        name: {
            "status": "HISTORICAL_EXPLORATORY_NOT_V2_V3",
            "closed_timestamped": (by_model.get(name) or {}).get("closed", 0),
            "baseline_net_r": (by_model.get(name) or {}).get("baseline_net_r"),
            "extra_15bps_each_side_net_r": (
                (by_model.get(name) or {}).get("stress") or {}
            ).get("15bps_extra_each_side_net_r"),
            "extra_50bps_each_side_net_r": (
                (by_model.get(name) or {}).get("stress") or {}
            ).get("50bps_extra_each_side_net_r"),
            "review_gate": (by_model.get(name) or {}).get(
                "review_gate", "NO_HISTORICAL_STRESS"),
            "not_portfolio_and_not_live": True,
        }
        for name in HISTORICAL_REVIEW_MODELS
    }


def build(state, paper, alpha_lab):
    """Advisory-only report; changes neither state nor PAPER registrations."""
    state = state if isinstance(state, dict) else {}
    trades = paper.get("trades", []) if isinstance(paper, dict) else []
    by_id = {t.get("id"): t for t in trades
             if isinstance(t, dict) and isinstance(t.get("id"), str)}
    pilot = ((state.get(PILOT_KEY) or {}).get("selected") or [])
    lab = (state.get(LAB_KEY) or {}).get("arms") or {}
    fresh = _fresh_rows(trades)
    cohort = [(t, 1.0) for t in fresh if t.get("status") == "closed"
              and _finite(t.get("net_r")) and
              isinstance(t.get("exit_ms"), int)]
    cohort.sort(key=lambda z: (z[0]["exit_ms"], z[0]["id"]))
    by_strategy = {}
    for name in HISTORICAL_REVIEW_MODELS:
        model = [(t, 1.0) for t in _fresh_rows(trades, name)
                 if t.get("status") == "closed" and _finite(t.get("net_r"))
                 and isinstance(t.get("exit_ms"), int)]
        model.sort(key=lambda z: (z[0]["exit_ms"], z[0]["id"]))
        by_strategy[name] = {**_stat(model), **_checkpoints(model),
                             "non_portfolio_raw_events": True}
    return {
        "version": VERSION,
        "status": "FROZEN_V2_V3_FORWARD_CHECKPOINTS_NO_LIVE",
        "review_every_n_valid_closed": REVIEW_STEP,
        "first_full_research_review_at_n": FIRST_DECISION_SAMPLE,
        "primary_v3": _arm_report(pilot, by_id),
        "parallel_frozen_selection_arms": {
            name: _arm_report((lab.get(name) or {}).get("events", []),
                              by_id, selected_only=True)
            for name in ARMS
        },
        "fresh_active_raw_cohort_not_portfolio": {
            **_stat(cohort), **_checkpoints(cohort),
            "models": by_strategy,
            "raw_event_results_cannot_be_added_as_portfolio_pct": True,
        },
        "independent_historical_cost_research_not_v2_v3": _historical_stress(alpha_lab),
        "recommendation": "KEEP_FROZEN_COLLECT_VALID_FORWARD_FILLS_AND_LOSSES",
        "auto_strategy_promotion": False,
        "auto_risk_increase": False,
        "historic_selectors_never_backfilled": True,
        "exchange_order_placement": False,
    }
