"""Prospective council comparison bypassing only the outer market-regime gate."""
from portfolio_selection_lab import update as select, STATE_KEY, VERSION, MODELS
from council_journal import update as legacy_targets

KEY='council_no_primary_v1'
ARM='COUNCIL_V3_NO_PRIMARY'


def update(root,state,paper,first_seen,market,now):
    candidates=[s for s in first_seen if s.get('strategy') in MODELS]
    branch=state.setdefault(KEY,dict(version=VERSION,started_ms=now,arms={}))
    shadow=legacy_targets(root,paper,candidates,market,'council_no_primary_targets.json')
    report=select({STATE_KEY:branch},shadow,candidates,now,arm_names=('COUNCIL_V3',))
    result=report['arms']['COUNCIL_V3']
    result.update(started_ms=branch['started_ms'],outer_primary_filter_required=False,
                  council_rules_unchanged=True,per_trade_risk_pct=1.,total_risk_cap_pct=2.,
                  target_policy='LEGACY_FIXED_SIGNAL_TARGET',minimum_closed_for_review=15,
                  live_enabled=False)
    return result
