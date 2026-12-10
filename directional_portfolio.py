"""Prospective PAPER LONG/SHORT allocator. No network or order execution."""
from math import isfinite
from bull_long_regime import identify, PREFIX, VERSION as BULL_VERSION
from paper_journal import (TARGET_POLICY, FULL_STOP_POLICY, FULL_STOP_REWARD_RATIO,
                           FUNDING_RESERVE, SLIP, planned_stop_loss)
from decision_council import VERSION as COUNCIL_VERSION

KEY='directional_paper_portfolio_v1'
VERSION='DIRECTIONAL_PAPER_SHARED_1_2_V1_20261127'
SHORTS=('EMA_PULLBACK_SHORT_1H','ROLLING_VWAP_REV_SHORT_15M')
BASE_LONGS=('SWEEP_REVERSAL_LONG_1H','FAILED_BREAKDOWN_LONG_1H')
LONGS=tuple(prefix+name for prefix in PREFIX.values() for name in BASE_LONGS)
TERMINAL=('closed','invalid','unverifiable')
H=3600000
PER_POSITION_RISK_PCT = 1.
TOTAL_STOP_RISK_PCT = 2.
MAX_POSITIONS = 2
MARGIN_CAP_PCT = 10.
PAPER_LEVERAGE = 5

def long_gate(candidate,market):
    fail=lambda reason:dict(allowed=False,reason=reason,live_allowed=False)
    if candidate.get('strategy') not in LONGS or candidate.get('side')!='LONG' or candidate.get('source')!='BingX':return fail('NOT_LONG_SCOPE')
    t=candidate.get('signal_open_ms')
    if not isinstance(t,int) or t%H or candidate.get('frame')!='1h':return fail('INVALID_SIGNAL_TIME')
    cutoff=t+H;btc=identify(market,cutoff)
    if btc.get('status')!='REGIME_CONFIRMED':return fail('BTC_BULL_OR_REVERSAL_NOT_CONFIRMED')
    if candidate['strategy'] not in tuple(PREFIX[btc['mode']]+n for n in BASE_LONGS):return fail('BULL_ALIAS_MODE_MISMATCH')
    # Local and ETH 1H must confirm upward movement at the signal close.
    for symbol in set([candidate['symbol'],'ETH']):
        rows=sorted([b for b in market.get((symbol,'1h'),[]) if isinstance(b.get('t'),int) and b['t']+H<=cutoff],key=lambda b:b['t'])[-100:]
        if len(rows)<60 or rows[-1]['t']+H!=cutoff:return fail(symbol+'_1H_MISSING_OR_STALE')
        if any(b['t']-a['t']!=H for a,b in zip(rows,rows[1:])):return fail(symbol+'_1H_GAP')
        if any(not isinstance(b.get('c'),(int,float)) or not isfinite(b['c']) or b['c']<=0 for b in rows):return fail(symbol+'_INVALID_PRICE')
        ema=[];v=rows[0]['c']
        for b in rows:v+=(b['c']-v)*2/21;ema.append(v)
        if not(rows[-1]['c']>ema[-1] and ema[-1]>ema[-4]):return fail(symbol+'_1H_NOT_BULL')
    return dict(allowed=True,reason='BTC_CONFIRMED_BULL_LOCAL_ETH_1H_UP',btc_mode=btc['mode'],signal_close_ms=cutoff,live_allowed=False)

def _legacy_reservations(state,raw):
    # Only the preceding portfolio owns a reservation. The COUNCIL_V3 lab
    # follows alternate exits and runs its own allocator as a comparison.
    rows=list(state.get('paper_portfolio_pilot_v1',{}).get('selected',[]))
    active={}
    for r in rows:
        if raw.get(r['id'],{}).get('status','missing') not in TERMINAL:
            old=active.get(r['id'])
            if old is None or r['risk_pct']>old['risk_pct']:active[r['id']]={'id':r['id'],'symbol':r['symbol'],'risk_pct':r['risk_pct']}
    return list(active.values())

def _refresh(events,raw):
    for e in events:
        if e['decision']!='SELECTED':continue
        r=raw.get(e['id'])
        if not r:e['raw_status']='MISSING_RESERVED';continue
        e['raw_status']=r['status']
        e.setdefault('target_policy', r.get('target_policy', 'LEGACY_FIXED_SIGNAL_TARGET'))
        if r.get('entry') is not None and 'notional_fraction' not in e:
            entry = r['entry']
            try:
                loss = planned_stop_loss(entry, r['stop'], r['side'],
                                         r.get('slippage_each_side', SLIP)) / entry
            except (TypeError, ValueError):
                loss = 0.
            if not isfinite(loss) or loss<=0:
                e['sizing_error']='INVALID_STOP_COST';continue
            e['notional_fraction'] = min(MARGIN_CAP_PCT * PAPER_LEVERAGE / 100,
                                         PER_POSITION_RISK_PCT / (100 * loss))
            e['planned_stop_risk_pct']=100*e['notional_fraction']*loss
            e['margin_pct']=100*e['notional_fraction']/PAPER_LEVERAGE
            e['price_risk_fraction']=abs(entry-r['stop'])/entry
        if r['status']=='closed' and isinstance(r.get('net_r'),(int,float)):
            e['raw_net_r']=r['net_r'];e['exit_ms']=r.get('exit_ms')
            if 'notional_fraction' in e:e['modeled_pnl_pct_fixed_reference']=r['net_r']*e['price_risk_fraction']*e['notional_fraction']*100
        if r['status'] in ('invalid','unverifiable'):e['invalid_reason']=r.get('reason')

def update(state,paper,screens,market,now_ms):
    doc=state.setdefault(KEY,{'version':VERSION,'started_ms':now_ms,'events':[]})
    if doc.get('version')!=VERSION:raise ValueError('Directional portfolio version mismatch')
    raw={r['id']:r for r in paper.get('trades',[])};events=doc['events'];_refresh(events,raw)
    legacy=_legacy_reservations(state,raw);known={r['id'] for r in events};added=[]
    for s in sorted(screens,key=lambda s:(s.get('screen_observed_ms',0),s['id'])):
        if s.get('strategy') not in LONGS+SHORTS or s['id'] in known:continue
        r=raw.get(s['id']);observed=s.get('screen_observed_ms');reason='SELECTED';direction=None
        if (not r or r.get('source')!='BingX' or r.get('strategy')!=s.get('strategy') or r.get('symbol')!=s.get('symbol')
            or r.get('side')!=s.get('side') or r.get('status')!='pending' or r.get('entry_ms') is not None
            or r.get('entry_policy')!='OBSERVED_NEXT_FUTURE_OPEN' or not isinstance(observed,int)
            or not isinstance(r.get('registered_at_ms'),int) or not isinstance(r.get('earliest_entry_ms'),int)
            or not r['registered_at_ms']<=observed<=now_ms or not now_ms<r['earliest_entry_ms']):reason='NOT_FRESH_PRE_ENTRY'
        elif r.get('target_policy') not in (FULL_STOP_POLICY, TARGET_POLICY):reason='NOT_NEW_2R_POLICY'
        elif s['strategy'] in LONGS:
            direction=long_gate(r,market)
            if not direction['allowed']:reason=direction['reason']
        elif r.get('side')!='SHORT' or not s.get('market_regime_gate',{}).get('primary_eligible'):reason='SHORT_REGIME_BLOCK'
        council=s.get('six_role_council',{})
        if reason=='SELECTED' and (council.get('version')!=COUNCIL_VERSION or council.get('status')!='PAPER_PASS'):reason='COUNCIL_NOT_PASS'
        active=legacy+[e for e in events if e['decision']=='SELECTED' and e.get('raw_status') not in TERMINAL]
        if reason=='SELECTED':
            if any(e['symbol']==r['symbol'] for e in active):reason='SAME_SYMBOL_RESERVED'
            elif (len(active) >= MAX_POSITIONS
                  or sum(e['risk_pct'] for e in active) + PER_POSITION_RISK_PCT > TOTAL_STOP_RISK_PCT + .000001):
                reason='SHARED_2PCT_CAP'
        e=dict(id=s['id'],symbol=s['symbol'],strategy=s['strategy'],side=s['side'],observed_ms=observed,
               decision=reason,risk_pct=PER_POSITION_RISK_PCT if reason=='SELECTED' else 0.,raw_status=r.get('status') if r else 'missing',
               direction_evidence=direction,council_status=council.get('status'),
               council_veto=council.get('hard_veto_reasons',[]),council_unverified=council.get('unverified_reasons',[]),
               real_order_submitted=False)
        events.append(e);known.add(e['id'])
        if reason=='SELECTED':added.append(e['id'])
    _refresh(events,raw)
    active=[e for e in events if e['decision']=='SELECTED' and e.get('raw_status') not in TERMINAL]
    def tally(selected):
        closed=[e for e in selected if e.get('raw_status')=='closed']
        return {'selected':len(selected),'closed':len(closed),'open':sum(e.get('raw_status')=='open' for e in selected),
                'pending':sum(e.get('raw_status')=='pending' for e in selected),
                'raw_net_r':round(sum(e.get('raw_net_r',0) for e in closed),6),
                'modeled_pnl_pct_fixed_reference':round(sum(e.get('modeled_pnl_pct_fixed_reference',0) for e in closed),6)}
    def stats(side):
        selected=[e for e in events if e['decision']=='SELECTED' and e['side']==side]
        groups={}
        for event in selected:
            groups.setdefault(event.get('target_policy', 'UNKNOWN'), []).append(event)
        return {**tally(selected), 'by_target_policy': {name: tally(rows) for name,rows in groups.items()}}
    return {'version':VERSION,'state_key':KEY,'started_ms':doc['started_ms'],'new_selected_ids':added,
            'long':stats('LONG'),'short':stats('SHORT'),'active_reserved_risk_pct':sum(e['risk_pct'] for e in active+legacy),
            'legacy_active_reservations':legacy,'models_long':list(LONGS),'models_short':list(SHORTS),
            'council_v3_comparison_reserves_main_risk':False,
            'per_trade_risk_cap_pct':PER_POSITION_RISK_PCT,'total_risk_cap_pct':TOTAL_STOP_RISK_PCT,
            'margin_cap_pct':MARGIN_CAP_PCT,'leverage_assumption':PAPER_LEVERAGE,
            'target_policy_for_new_signals':FULL_STOP_POLICY,'planned_reward_to_stop_ratio':FULL_STOP_REWARD_RATIO,
            'funding_in_pnl':False,'funding_reserve_notional_pct':100*FUNDING_RESERVE,
            'gap_loss_can_exceed_planned_risk':True,'recent_decisions':events[-10:],'live_orders_enabled':False}
