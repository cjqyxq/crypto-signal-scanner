"""Research-only readiness board for profitable BingX PAPER models and portfolios.

The frozen V3 is ONE selection arm, not a trading strategy or the unique
decision gate. This board ranks EMA and Bounce alongside independently
risk-capped candidate portfolios, without adding together overlapping trade
cohorts, unlocking live orders or making a profitability claim from raw R.
"""
from math import isfinite

VERSION = "PROFITABLE_MODEL_READINESS_V1_20261121"
TARGET_CLOSED_MODEL = 30
FIRST_PORTFOLIO_CHECKPOINT = 10
PORTFOLIO_REVIEW = 30

MODELS = (
    ("EMA_PULLBACK_SHORT_1H", "PRIORITY", "FIRST_SEEN"),
    ("BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H", "PRIORITY", "BOUNCE_ONLY_2SLOT"),
    ("ROLLING_VWAP_REV_SHORT_15M", "WATCH", "FIRST_SEEN"),
)
PORTFOLIOS = (
    ("EMA_VWAP_FIRST_SEEN_2SLOT", "selection", "FIRST_SEEN"),
    ("EMA_BOUNCE_2SLOT", "bounce", "BOUNCE_EMA_2SLOT"),
    ("BOUNCE_ONLY_2SLOT", "bounce", "BOUNCE_ONLY_2SLOT"),
    ("EMA_BOUNCE_PUBLIC_BOOK_2SLOT", "bounce",
     "BOUNCE_EMA_PUBLIC_BOOK_2SLOT"),
    ("FROZEN_V3_CONTROL", "selection", "COUNCIL_V3"),
)


def _whole_nonnegative(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def build(research_checkpoints, selection_lab, bounce_forward):
    """Pure read-only report from already computed prospective and diagnostic data."""
    research = research_checkpoints or {}
    raw = ((research.get("fresh_active_raw_cohort_not_portfolio") or {})
           .get("models") or {})
    stress = research.get("independent_historical_cost_research_not_v2_v3") or {}
    arms = (selection_lab or {}).get("arms") or {}
    bounce = (bounce_forward or {}).get("arms") or {}
    model_rows = []
    for name, priority, reference in MODELS:
        info = raw.get(name) or {}
        historical = stress.get(name) or {}
        n = _whole_nonnegative(info.get("closed"))
        value = info.get("sum_raw_r")
        stress50 = historical.get("extra_50bps_each_side_net_r")
        model_rows.append({
            "model": name,
            "priority": priority,
            "raw_closed_non_portfolio": n,
            "raw_wins": _whole_nonnegative(info.get("wins")),
            "raw_losses": _whole_nonnegative(info.get("losses")),
            "raw_sum_model_r_not_account_pct":
                round(value, 5) if _finite_number(value) else None,
            "raw_to_30_closed": max(0, TARGET_CLOSED_MODEL-n),
            "raw_30_gate":
                "HISTORICAL_MODEL_REVIEW_ONLY_NO_LIVE" if n >= 30 else
                "RAW_SAMPLE_INCOMPLETE",
            "reference_portfolio": reference,
            "historical_extra_50bps_each_side_total_r":
                stress50 if _finite_number(stress50) else None,
            "high_cost_stress_warning":
                bool(_finite_number(stress50) and stress50 <= 0),
            "frozen_entry_selection_still_required": True,
            "not_a_real_portfolio_return": True,
            "model_fill_verified": False,
        })
    portfolio_rows = []
    for name, source, key in PORTFOLIOS:
        info = (arms if source == "selection" else bounce).get(key) or {}
        n = _whole_nonnegative(info.get("closed"))
        net = (info.get("net_r_selected") if source == "selection"
               else info.get("sum_closed_model_R"))
        portfolio_rows.append({
            "name": name,
            "model_cohort": ("EMA_AND_VWAP" if name.startswith("EMA_VWAP")
                             else "BOUNCE_AND_EMA" if "EMA_BOUNCE" in name
                             else "BOUNCE_ONLY" if name == "BOUNCE_ONLY_2SLOT"
                             else "EMA_AND_VWAP_STRICT_CONTROL"),
            "closed_at_1pct_per_trade_shadow": n,
            "wins": _whole_nonnegative(info.get("wins")),
            "losses": _whole_nonnegative(info.get("losses")),
            "sum_model_r_on_selected_closes":
                round(net, 5) if _finite_number(net) else None,
            "missing_until_first_10_closed":
                max(0, FIRST_PORTFOLIO_CHECKPOINT-n),
            "missing_until_30_closed": max(0, PORTFOLIO_REVIEW-n),
            "review_stage": ("30_CLOSED_REQUIRES_COST_REGIME_INDEPENDENCE_AUDIT"
                             if n >= PORTFOLIO_REVIEW else
                             "10_CLOSED_PRELIMINARY_REVIEW" if n >= FIRST_PORTFOLIO_CHECKPOINT
                             else "COLLECT_FORWARD_PORTFOLIO_CLOSES"),
            "max_2pct_simultaneously_assumed": True,
            "model_fills_only_no_exchange_execution_proof": True,
            "not_real_trading_pnl": True,
        })
    return {
        "version": VERSION,
        "status": "PROFITABLE_MODELS_RESEARCH_PRIORITIZED_NOT_AUTO_LIVE",
        "research_priority_models": [
            "EMA_PULLBACK_SHORT_1H", "BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H"],
        "watch_model": "ROLLING_VWAP_REV_SHORT_15M",
        "v3_is_selection_filter_not_standalone_strategy": True,
        "model_rows": model_rows,
        "parallel_portfolio_rows": portfolio_rows,
        "next_futures_manual_pilot_proposed_risk_fraction_pct": 0.5,
        "pilot_proposed_only_no_permission_to_trade": True,
        "manual_live_conditions": (
            "independent chronological portfolio close analysis",
            "positive after realistic fees, spread and 15/50bps stresses",
            "different market regimes and exit-time concentration check",
            "stop placement and exchange size verified at decision time",
            "user approval required for any manual trade",
        ),
        "overlapping_events_not_additive": True,
        "no_hindsight_backfill": True,
        "frozen_v3_unchanged": True,
        "live_order_execution_enabled": False,
    }
