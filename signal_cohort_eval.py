"""Prospective screen-vs-raw PAPER cohort analysis.

Exact candidate IDs are joined to their own frozen first-observation screen;
never fit weights, alter entries, infer fills or infer profitability from scores.
A screen made after the next-bar open cannot justify an actual next-open fill.
"""
from collections import defaultdict
from math import isfinite
from vwap_trend_modes import VWAP_LONG, VWAP_SHORT, VERSION as VWAP_MODE_VERSION
from smart_money_radar import TECH_NAMES as SMR_TECH, VERSION as SMR_VERSION
from decision_council import VERSION as COUNCIL_VERSION, DECISIONS as COUNCIL_DECISIONS

MIN_CLOSED_PER_COHORT=30
SHORTLIST='RESEARCH_SHORTLIST_NOT_LIVE'

def _stat(rows):
    values=[float(r['net_r']) for r in rows if isinstance(r.get('net_r'),(float,int)) and isfinite(r['net_r'])]
    n=len(values);wins=sum(x>0 for x in values)
    plus=sum(x for x in values if x>0)
    minus=-sum(x for x in values if x<0)
    return {'closed':n,'wins':wins,'net_r':round(sum(values),5),
            'mean_net_r':round(sum(values)/n,5) if n else None,
            'profit_factor':round(plus/minus,4) if minus else None,
            'profit_factor_note':'UNDEFINED_NO_LOSSES' if n and not minus else None}

def evaluate(history,journal):
    records=history.get('records',[]) if isinstance(history,dict) else []
    trades=journal.get('trades',[]) if isinstance(journal,dict) else []
    # The FIRST screen of a candidate, never a revised score after the outcome.
    screens={}
    for row in records:
        if not isinstance(row,dict):continue
        key=row.get('id')
        if isinstance(key,str) and key not in screens:
            screens[key]=row
    matched={};late=0;after_exit=0;unregistered=0;legacy_excluded=0
    for trade in trades:
        ident=trade.get('id')
        if ident not in screens:continue
        row=screens[ident]
        # Do not combine old hypothetical next-open entries with entries
        # demonstrably scheduled after real signal detection.
        if trade.get('entry_policy')!='OBSERVED_NEXT_FUTURE_OPEN':
            legacy_excluded+=1
            continue
        event=row.get('screen_observed_ms')
        if not isinstance(event,(float,int)):continue
        if trade.get('status')=='closed' and trade.get('exit_ms') is not None and event>=trade['exit_ms']:
            after_exit+=1
            continue  # Outcome already known at screening time.
        if trade.get('entry_ms') is not None and event>=trade['entry_ms']:
            late+=1
            continue  # Retrospective risk filter cannot be credited.
        matched[ident]=(trade,row)
    # Some signals never registered because duplicate/invalid/etc.
    unregistered=sum(1 for ident in screens if ident not in {x.get('id') for x in trades})
    cohort=defaultdict(list);families=defaultdict(lambda:defaultdict(list))
    pending=defaultdict(int)
    for trade,row in matched.values():
        group='SHORTLIST' if row.get('status')==SHORTLIST else 'OTHER_SCREENED'
        if trade.get('status')=='closed':
            cohort[group].append(trade)
            families[trade.get('strategy','UNKNOWN')][group].append(trade)
        elif trade.get('status') in ('pending','open'):
            pending[group]+=1
    # V2 is a separately frozen shadow entry filter, never fitted on outcomes.
    # Old first-observation screens without V2 are excluded rather than
    # retroactively labeled with price action observed after their entry.
    v2=defaultdict(list)
    legacy_no_v2=0
    for trade,row in matched.values():
        label=row.get('entry_v2_shadow')
        if not isinstance(label,dict):
            legacy_no_v2+=1
            continue
        status=label.get('status')
        if status in ('PASS_SHADOW','REJECT_SHADOW','UNVERIFIED_SHADOW') and trade.get('status')=='closed':
            v2[status].append(trade)
    v2_pass=_stat(v2['PASS_SHADOW'])
    v2_reject=_stat(v2['REJECT_SHADOW'])
    v2_unverified=_stat(v2['UNVERIFIED_SHADOW'])
    v2_sufficient=(v2_pass['closed']>=MIN_CLOSED_PER_COHORT
                   and v2_reject['closed']>=MIN_CLOSED_PER_COHORT)
    v2_report={'status':'REVIEW_ONLY' if v2_sufficient else
               'INSUFFICIENT_PROSPECTIVE_V2_SAMPLE',
               'pass':v2_pass,'reject':v2_reject,'unverified':v2_unverified,
               'matched_without_frozen_v2':legacy_no_v2,
               'required_closed_per_arm':MIN_CLOSED_PER_COHORT,
               'no_retroactive_reclassification':True,
               'no_causal_or_live_claim':True}
    # V3 weak-entry hypotheses are frozen on FIRST observation only.
    # Keep older candidates out; do not backfit their screens from outcomes.
    v3=defaultdict(list)
    v3_by_model=defaultdict(lambda:defaultdict(list))
    v3_legacy=0
    for trade,row in matched.values():
        label=row.get('weak_entry_v3_shadow')
        if not isinstance(label,dict):
            v3_legacy+=1
            continue
        status=label.get('status')
        if trade.get('status')!='closed':
            continue
        if status in ('PASS_SHADOW_V3','REJECT_SHADOW_V3','UNVERIFIED_V3'):
            v3[status].append(trade)
            v3_by_model[trade.get('strategy','UNKNOWN')][status].append(trade)
    v3_pass=_stat(v3['PASS_SHADOW_V3'])
    v3_reject=_stat(v3['REJECT_SHADOW_V3'])
    v3_result={
        'status':'REVIEW_ONLY_NEVER_LIVE' if
            min(v3_pass['closed'],v3_reject['closed'])>=MIN_CLOSED_PER_COHORT
            else 'INSUFFICIENT_FROZEN_WEAK_V3_SAMPLE',
        'pass':v3_pass,
        'reject':v3_reject,
        'unverified':_stat(v3['UNVERIFIED_V3']),
        'by_model':{name:{status:_stat(rows) for status,rows in groups.items()}
                    for name,groups in sorted(v3_by_model.items())},
        'matched_without_first_observation_v3':v3_legacy,
        'required_closed_per_arm':MIN_CLOSED_PER_COHORT,
        'hypothesis_not_validated':True,
        'original_paper_unchanged':True,
        'no_live_orders':True}
    # VWAP two-direction experiment: first-observation, pre-entry ONLY.
    # Old records without this frozen label never join the new comparison.
    vw = defaultdict(list)
    vw_by_side = defaultdict(lambda: defaultdict(list))
    vw_pending = defaultdict(int)
    vw_without_frozen = 0
    vw_labeled = 0
    vw_statuses = ('PASS_TREND_MODE', 'REJECT_OPPOSITE_TREND',
                   'PAUSE_NO_CLEAR_TREND', 'UNVERIFIED_MODE')
    for trade,row in matched.values():
        name = trade.get('strategy')
        if name not in (VWAP_LONG, VWAP_SHORT):
            continue
        label = row.get('vwap_trend_mode_shadow')
        if (not isinstance(label,dict) or
                label.get('version') != VWAP_MODE_VERSION):
            vw_without_frozen += 1
            continue
        status = label.get('status')
        if status not in vw_statuses:
            continue
        vw_labeled += 1
        if trade.get('status') == 'closed':
            vw[status].append(trade)
            vw_by_side[name][status].append(trade)
        elif trade.get('status') in ('open', 'pending'):
            vw_pending[status] += 1
    vw_pass = _stat(vw['PASS_TREND_MODE'])
    vw_reject = _stat(vw['REJECT_OPPOSITE_TREND'])
    vw_paused = _stat(vw['PAUSE_NO_CLEAR_TREND'])
    vw_unverified = _stat(vw['UNVERIFIED_MODE'])
    vw_long_pass = _stat(vw_by_side[VWAP_LONG]['PASS_TREND_MODE'])
    vw_short_pass = _stat(vw_by_side[VWAP_SHORT]['PASS_TREND_MODE'])
    vw_result = {
        'status': ('REVIEW_ONLY_NEVER_LIVE' if
                   min(vw_long_pass['closed'],vw_short_pass['closed']) >= MIN_CLOSED_PER_COHORT
                   else 'INSUFFICIENT_PROSPECTIVE_VWAP_TREND_SAMPLE'),
        'model_version': VWAP_MODE_VERSION,
        'rule': 'Only BTC 4H closed candle versus EMA20 plus 3-bar EMA20 slope; '
                'LONG in uptrend, SHORT in downtrend, otherwise no entry',
        'pass': vw_pass, 'reject': vw_reject,
        'pause': vw_paused, 'unverified': vw_unverified,
        'by_side': {
            name: {status: _stat(vw_by_side[name][status])
                   for status in vw_statuses}
            for name in (VWAP_LONG,VWAP_SHORT)},
        'historical_first_screens_without_frozen_trend_mode': vw_without_frozen,
        'prospectively_labeled': vw_labeled,
        'pending_or_open_by_label': dict(vw_pending),
        'required_pass_closed_per_direction': MIN_CLOSED_PER_COHORT,
        'past_trades_not_reclassified': True,
        'no_lookahead': True,
        'paper_only': True,
        'live_allowed': False,
        'performance_not_proven': True
    }
    # Frozen SMART MONEY RADAR labels are separate, not traded retrospectively.
    # On-chain is NOT CONNECTED, so this is derivatives vs technical PAPER only.
    smr_groups=defaultdict(list)
    smr_pending=defaultdict(int)
    smr_untagged=0
    for trade,row in matched.values():
        if trade.get('strategy') not in SMR_TECH:
            continue
        lbl=row.get('smart_money_radar_shadow')
        if not isinstance(lbl,dict) or lbl.get('version')!=SMR_VERSION:
            smr_untagged+=1
            continue
        status=lbl.get('status')
        if status not in ('DERIV_PLUS_VWAP_SMC','OPPOSITE_DERIV_DIRECTION',
                          'NO_DERIV_ANOMALY','INSUFFICIENT_DERIV_DATA'):
            continue
        if trade.get('status')=='closed':
            smr_groups[status].append(trade)
        elif trade.get('status') in ('pending','open'):
            smr_pending[status]+=1
    smr_report={
        'version':SMR_VERSION,
        'status':'PROSPECTIVE_DERIV_TECH_RESEARCH_NEVER_LIVE',
        'by_frozen_label':{name:_stat(smr_groups[name]) for name in (
            'DERIV_PLUS_VWAP_SMC','OPPOSITE_DERIV_DIRECTION',
            'NO_DERIV_ANOMALY','INSUFFICIENT_DERIV_DATA')},
        'pending_by_label':dict(smr_pending),
        'historical_unlabeled_excluded':smr_untagged,
        'required_closed_per_arm':MIN_CLOSED_PER_COHORT,
        'onchain_status':'ONCHAIN_PROVIDER_NOT_CONNECTED',
        'three_source_performance':'UNAVAILABLE_NOT_ZERO',
        'first_observation_only':True,'live_allowed':False,
        'retrospective_join_forbidden':True
    }
    # Six independent deterministic roles, frozen on FIRST observation.
    # Only exact PAPER journal IDs observed BEFORE virtual entry are counted.
    council=defaultdict(list)
    council_by_model=defaultdict(lambda:defaultdict(list))
    council_pending=defaultdict(int)
    council_legacy=0
    council_labeled=0
    for trade,row in matched.values():
        label=row.get('six_role_council')
        if not isinstance(label,dict) or label.get('version')!=COUNCIL_VERSION:
            council_legacy+=1
            continue
        decision=label.get('status')
        if decision not in COUNCIL_DECISIONS:
            continue
        council_labeled+=1
        if trade.get('status')=='closed':
            council[decision].append(trade)
            council_by_model[trade.get('strategy','UNKNOWN')][decision].append(trade)
        elif trade.get('status') in ('open','pending'):
            council_pending[decision]+=1
    council_report={
        'version':COUNCIL_VERSION,
        'status':'RESEARCH_REVIEW_ONLY_NEVER_LIVE' if
            min(len(council['PAPER_PASS']),len(council['PAPER_BLOCK']))>=MIN_CLOSED_PER_COHORT
            else 'INSUFFICIENT_FROZEN_SIX_ROLE_SAMPLE',
        'by_decision':{decision:_stat(council[decision])
                       for decision in COUNCIL_DECISIONS},
        'by_strategy':{name:{decision:_stat(groups[decision])
                            for decision in COUNCIL_DECISIONS}
                       for name,groups in sorted(council_by_model.items())},
        'pending_by_decision':dict(council_pending),
        'historical_unlabeled_excluded':council_legacy,
        'prospectively_labeled':council_labeled,
        'required_closed_per_arm':MIN_CLOSED_PER_COHORT,
        'source':'NATIVE_BINGX_FROZEN_FIRST_OBSERVATION_PAPER',
        'no_causal_improvement_claim':True,
        'raw_paper_unchanged':True,'live_allowed':False,
        'correlated_models_not_independent_portfolio':True,
        'news_feed_connected':False,'actual_account_risk_verified':False}
    baseline=_stat(cohort['SHORTLIST']+cohort['OTHER_SCREENED'])
    shortlisted=_stat(cohort['SHORTLIST']);other=_stat(cohort['OTHER_SCREENED'])
    sufficient=(shortlisted['closed']>=MIN_CLOSED_PER_COHORT and
                other['closed']>=MIN_CLOSED_PER_COHORT)
    return {'status':('REVIEW_COMPARISON_ONLY' if sufficient else
                      'INSUFFICIENT_SCREENED_PROSPECTIVE_SAMPLE'),
            'method':'FIRST_OBSERVED_SCREEN_EXACT_TRADE_ID_JOIN',
            'screen_record_count':len(screens),'matched_trade_count':len(matched),
            'unregistered_candidate_count':unregistered,
            'screens_at_or_after_entry_excluded':late,
            'legacy_unobserved_entry_excluded':legacy_excluded,
            'screens_at_or_after_exit_excluded':after_exit,
            'risk_note':'Only future-open entries registered after actual detection; book snapshots still not a fill guarantee',
            'causal_improvement_claim':False,'live_allowed':False,
            'required_closed_per_cohort':MIN_CLOSED_PER_COHORT,
            'baseline_screened_only':baseline,
            'shortlist':{**shortlisted,'pending_or_open':pending['SHORTLIST']},
            'other_screened':{**other,'pending_or_open':pending['OTHER_SCREENED']},
            'entry_v2_shadow_comparison':v2_report,
            'weak_entry_v3_shadow_comparison':v3_result,
            'vwap_trend_modes_shadow_comparison':vw_result,
            'smart_money_radar_shadow_comparison':smr_report,
            'six_role_council_comparison':council_report,
            'by_model':{model:{group:_stat(rs) for group,rs in groups.items()}
                        for model,groups in sorted(families.items())}}
