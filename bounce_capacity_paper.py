"""Independent prospective PAPER-only capacity test for the currently excluded Bounce model.

This experiment never modifies frozen V3, existing PAPER fills, BingX funds,
trade alerts, risk settings, or live orders.

Each arm reserves 1% stop risk per distinct model position, 2% total;
one symbol at a time. All decisions are locked at first observation strictly
before a possible future PAPER entry. No hindsight or historical backfill.
"""
from collections import Counter
from math import isfinite

VERSION = "BOUNCE_CAPACITY_FORWARD_V1_20261121_FROZEN"
STATE_KEY = "bounce_capacity_forward_v1"
BOUNCE = "BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H"
EMA = "EMA_PULLBACK_SHORT_1H"
VWAP = "ROLLING_VWAP_REV_SHORT_15M"
ARMS = (
    "BOUNCE_ONLY_2SLOT",
    "BOUNCE_EMA_2SLOT",
    "BOUNCE_EMA_PUBLIC_BOOK_2SLOT",
)
CAP_SLOTS = 2
PER_SLOT_RISK_PCT = 1.
TERMINAL = frozenset(("closed", "invalid", "unverifiable"))


def _finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x)


def _allowed(arm, strategy):
    if arm == "BOUNCE_ONLY_2SLOT":
        return strategy == BOUNCE
    return strategy in (BOUNCE, EMA)


def _book_ok(screen):
    """Public pre-entry book snapshot; estimates only, not real fills."""
    if screen.get("execution") != "CURRENT_SNAPSHOT_PASS_NOT_EXECUTION_PROOF":
        return False
    council = screen.get("six_role_council") or {}
    skeptic = council.get("skeptic") or {}
    objections = skeptic.get("three_independent_objections") or []
    return any(
        isinstance(a, dict)
        and a.get("check") == "LIQUIDITY_AND_FILL"
        and a.get("finding") == "PUBLIC_SNAPSHOT_ACCEPTABLE_NOT_FILL_PROOF"
        for a in objections
    )


def _refresh(entries, raw):
    for e in entries:
        record = raw.get(e["id"])
        if not record:
            e["status"] = "MISSING_SOURCE_RESERVED"
            continue
        e["status"] = record.get("status")
        if e["status"] == "closed" and _finite(record.get("net_r")):
            e["net_r"] = record["net_r"]
            e["exit_ms"] = record.get("exit_ms")
        else:
            e.pop("net_r", None)


def _report(events, selected_new):
    chosen = [x for x in events if x["decision"] == "SELECTED"]
    closed = sorted((x for x in chosen if x.get("status") == "closed"
                     and _finite(x.get("net_r"))),
                    key=lambda e: (e.get("exit_ms") or 0, e["id"]))
    wins = sum(x["net_r"] > 0 for x in closed)
    gains = sum(x["net_r"] for x in closed if x["net_r"] > 0)
    losses = -sum(x["net_r"] for x in closed if x["net_r"] < 0)
    eq = peak = dd = 0.
    for x in closed:
        eq += x["net_r"] * PER_SLOT_RISK_PCT
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    live = [x for x in chosen if x.get("status") not in TERMINAL]
    canceled = [x for x in chosen if x.get("status") == "invalid"]
    missing = [x for x in chosen if x.get("status") == "unverifiable"]
    return {
        "screened_prospectively": len(events),
        "selected": len(chosen),
        "selected_new_this_scan": selected_new,
        "closed": len(closed),
        "wins": wins,
        "losses": len(closed) - wins,
        "win_rate_pct": round(100*wins/len(closed), 2) if closed else None,
        "sum_closed_model_R": round(sum(x["net_r"] for x in closed), 5),
        "fixed_reference_pct_model": round(eq, 5),
        "max_closed_drawdown_fixed_reference_pct_model": round(dd, 5),
        "profit_factor": round(gains/losses, 4) if losses else None,
        "profit_factor_note": "NO_LOSS" if closed and not losses else
                              "NO_CLOSED_TRADES" if not closed else None,
        "invalid_before_fill": len(canceled),
        "unverifiable_without_fill_proof": len(missing),
        "active_reserved_stop_risk_pct": len(live)*PER_SLOT_RISK_PCT,
        "active": len(live),
        "rejection_counts": dict(sorted(Counter(x["decision"] for x in events).items())),
        "profit_independent_of_other_arms": False,
        "actual_execution_verified": False,
    }


def update(state, paper, fresh_screen, observed_ms):
    """Forward-only update at first screen; independent arms never backfill wins."""
    if not isinstance(state, dict) or not isinstance(paper, dict):
        raise ValueError("invalid state")
    slot = state.setdefault(STATE_KEY, {"version": VERSION, "arms": {}})
    if slot.get("version") != VERSION:
        raise ValueError("frozen bounce capacity rule mismatch")
    raw = {t.get("id"): t for t in paper.get("trades", [])
           if isinstance(t, dict) and isinstance(t.get("id"), str)}
    candidates = []
    invalid = 0
    for s in fresh_screen:
        if not isinstance(s, dict) or s.get("strategy") not in (BOUNCE, EMA):
            continue
        src = raw.get(s.get("id"))
        at = s.get("screen_observed_ms")
        if (not src or s.get("source") != "BingX"
                or src.get("source") != "BingX"
                or src.get("strategy") != s.get("strategy")
                or src.get("symbol") != s.get("symbol")
                or src.get("entry_policy") != "OBSERVED_NEXT_FUTURE_OPEN"
                or not isinstance(at, int) or not isinstance(observed_ms, int)
                or not isinstance(src.get("registered_at_ms"), int)
                or not isinstance(src.get("earliest_entry_ms"), int)
                or at > observed_ms or not
                src["registered_at_ms"] <= at < src["earliest_entry_ms"]
                or src.get("status") != "pending"
                or src.get("entry_ms") is not None):
            invalid += 1
            continue
        candidates.append((s, src))
    # Stable and independent of what any future price did.
    candidates.sort(key=lambda z: (z[0]["screen_observed_ms"], z[0]["id"]))
    reports = {}
    for arm in ARMS:
        entries = slot.setdefault("arms", {}).setdefault(arm, {"events": []})["events"]
        _refresh(entries, raw)
        seen = {x["id"] for x in entries}
        new = 0
        for screen, src in candidates:
            if not _allowed(arm, src["strategy"]) or screen["id"] in seen:
                continue
            active = [x for x in entries
                      if x["decision"] == "SELECTED"
                      and x.get("status") not in TERMINAL]
            if arm.endswith("PUBLIC_BOOK_2SLOT") and not _book_ok(screen):
                decision = "BLOCK_BOOK_NOT_VERIFIED"
            elif any(x["symbol"] == src["symbol"] for x in active):
                decision = "BLOCK_SAME_SYMBOL"
            elif len(active) >= CAP_SLOTS:
                decision = "BLOCK_TWO_SLOTS_MAX"
            else:
                decision = "SELECTED"
                new += 1
            entries.append({
                "id": screen["id"],
                "symbol": src["symbol"],
                "strategy": src["strategy"],
                "decision": decision,
                "selected_observed_ms": screen["screen_observed_ms"],
                "earliest_entry_ms": src["earliest_entry_ms"],
                "status": src["status"],
                "risk_pct": PER_SLOT_RISK_PCT if decision == "SELECTED" else 0.,
                "live_order_submitted": False,
            })
            seen.add(screen["id"])
        _refresh(entries, raw)
        reports[arm] = _report(entries, new)
    return {
        "version": VERSION,
        "status": "INDEPENDENT_FORWARD_ONLY_PAPER",
        "models_allowed": [BOUNCE, EMA],
        "arms": reports,
        "invalid_first_observations_not_enrolled": invalid,
        "per_slot_stop_risk_pct": PER_SLOT_RISK_PCT,
        "total_simultaneous_stop_risk_pct": CAP_SLOTS*PER_SLOT_RISK_PCT,
        "max_distinct_symbols": CAP_SLOTS,
        "rank_first_screen_observed_then_id_no_future_information": True,
        "same_market_event_correlations_possible": True,
        "no_historical_backfill": True,
        "never_sum_different_arms": True,
        "untested_real_fill_slippage": True,
        "not_a_real_portfolio": True,
        "live_orders_enabled": False,
    }
