"""Experimental *screening* of PAPER candidates, not a trading algorithm.

Source boundaries:
- signal/volume/regime metrics use only native BingX candles closed at
  or before the candidate's signal candle close;
- book snapshots are measured AFTER the alert and cannot prove execution
  at the journal's hypothetical next-bar open;
- scores have NO calibrated probability, return forecast, or live authority.
All raw candidates stay in the original PAPER log for unbiased comparisons.
"""
from collections import Counter
from math import isfinite
from paper_journal import STEPS
from entry_gate_v2 import evaluate as shadow_entry_v2
from weak_entry_v3 import evaluate as weak_entry_v3
from vwap_trend_modes import evaluate as vwap_trend_mode, VWAP_LONG, VWAP_SHORT
from smart_money_radar import technical_label as smart_money_radar_label, TECH_NAMES as SMART_RADAR_TECH
from decision_council import evaluate as council_evaluate, VERSION as COUNCIL_VERSION
from market_regime_gate import evaluate_candidate as regime_gate_candidate

def _at_signal(bars, signal_open, step, limit=80):
    if not bars:return []
    # Truncate data strictly at signal's completed candle. Ignore later bars.
    earlier=[b for b in bars if b['t']<=signal_open]
    if not earlier or earlier[-1]['t']!=signal_open:return []
    return earlier[-limit:]

def _ema(closes,period=20):
    if len(closes)<period:return None
    x=closes[0];a=2/(period+1)
    for v in closes[1:]:x=a*v+(1-a)*x
    return x

def _execution(book):
    if not book or book.get('status')!='OK':
        return 'NO_SYNCHRONIZED_BOOK_EVIDENCE'
    spread=book.get('spread_bps')
    bid=book.get('bid_depth_within_0_5pct_usdt')
    ask=book.get('ask_depth_within_0_5pct_usdt')
    costs=(book.get('buy_sweep_cost_bps'),book.get('sell_sweep_cost_bps'))
    if not all(isinstance(z,(int,float)) and isfinite(z) for z in (spread,bid,ask)):
        return 'BOOK_METRICS_UNVERIFIED'
    if spread>20:return 'CURRENT_BOOK_WIDE_SPREAD'
    if min(bid,ask)<500 or any(z is None for z in costs):
        return 'CURRENT_BOOK_THIN'
    return 'CURRENT_SNAPSHOT_PASS_NOT_EXECUTION_PROOF'

def screen(candidates,market,books,paper_journal,now_ms,radar_state=None):
    """Only observational research screening; do NOT veto PAPER registration."""
    active=paper_journal.get('trades',[]) if isinstance(paper_journal,dict) else []
    out=[];seen=set()
    for c in candidates:
        sym=c.get('symbol');tf=c.get('frame');name=c.get('strategy')
        side=c.get('side');t=c.get('signal_open_ms')
        if (c.get('source')!='BingX' or tf not in STEPS or
            not isinstance(t,int) or side not in ('LONG','SHORT')):
            continue
        key=f'{sym}:{tf}:{name}:{t}'
        if key in seen:continue
        seen.add(key)
        close_ms=t+STEPS[tf]
        bar=_at_signal(market.get((sym,tf)),t,STEPS[tf])
        technical={}
        valid=bool(len(bar)>=22 and close_ms<=now_ms)
        score=0
        if valid:
            current=bar[-1]
            v20=sum(x['v'] for x in bar[-21:-1])/20
            vratio=current['v']/v20 if v20>0 else None
            technical['volume_ratio']=round(vratio,3) if vratio is not None else None
            volume_confirmation=bool(vratio is not None and vratio>=1.2)
            technical['volume_confirmation']=volume_confirmation
            score+=int(volume_confirmation)
            risk=abs(current['c']-c.get('stop',current['c']))
            risk_pct=risk/current['c'] if current['c']>0 else 0
            technical['stop_distance_pct']=round(risk_pct*100,3)
            risk_sensible=.003<=risk_pct<=.08
            technical['stop_distance_screen_pass']=risk_sensible
            score+=int(risk_sensible)
            curr_pct=(current['h']-current['l'])/current['c'] if current['c'] else 0
            technical['bar_range_pct']=round(curr_pct*100,3)
            # A range too tiny for quoted costs or an extreme candle warrants caution.
            reasonable_bar=.001<=curr_pct<=.15
            technical['reasonable_bar_range']=reasonable_bar
            score+=int(reasonable_bar)
            btc=market.get(('BTC','4h'))
            aligned=[x for x in (btc or []) if x['t']+STEPS['4h']<=close_ms]
            # Use only already-closed BTC 4H bars; never current partial bar.
            if len(aligned)>=20:
                last=aligned[-1]['c'];ref=_ema([x['c'] for x in aligned],20)
                btc_bull=last>=ref
                technical['btc_4h_regime']='BULL' if btc_bull else 'BEAR'
                technical['btc_regime_matches_side']=(btc_bull and side=='LONG') or (not btc_bull and side=='SHORT')
                # For reversal strategies a countertrend setup can be intended.
                if not name.startswith(('SWEEP_','FAILED_','ROLLING_','BOUNCE_','WATCH_PHOENIX_')):
                    score+=int(technical['btc_regime_matches_side'])
            else:
                technical['btc_4h_regime']='UNVERIFIED'
        entry_v2=shadow_entry_v2(c,market)
        weak_v3=weak_entry_v3(c,market)
        vwap_mode=vwap_trend_mode(c,market)
        smart_radar=smart_money_radar_label(c,market,radar_state or {})
        council=council_evaluate(c,market,books.get(sym),paper_journal,now_ms)
        # Separate raw PAPER benchmark from primary regime-qualified selection.
        regime_gate=regime_gate_candidate(c,market)
        book=books.get(sym)
        execution=_execution(book)
        same_side=sum(1 for z in active if z.get('status')=='open' and
                      z.get('side')==side and z.get('symbol')!=sym)
        # Correlation is NOT measured: same-direction count is a proxy only.
        if not valid:
            status='MISSING_OR_STALE_NATIVE_SIGNAL_BAR'
        elif execution.startswith('CURRENT_BOOK_') and execution!='CURRENT_SNAPSHOT_PASS_NOT_EXECUTION_PROOF':
            status='EXECUTION_WATCH_RISK'
        elif same_side>=3:
            status='DIRECTIONAL_EXPOSURE_WATCH'
        elif execution!='CURRENT_SNAPSHOT_PASS_NOT_EXECUTION_PROOF':
            status='EXECUTION_DATA_UNVERIFIED'
        elif score>=3:
            status='RESEARCH_SHORTLIST_NOT_LIVE'
        else:
            status='RESEARCH_ONLY'
        out.append({'id':key,'symbol':sym,'strategy':name,'side':side,
                    'frame':tf,'signal_close_ms':close_ms,
                    'screen_observed_ms':now_ms,'source':'BingX',
                    'observation_delay_sec':round(max(0,now_ms-close_ms)/1000,1),
                    'next_open_model_before_observation':now_ms>close_ms,
                    'quality_checks_passed':score,'quality_checks_possible':4,
                    'technical':technical,'execution':execution,
                    'entry_v2_shadow':entry_v2,
                    'weak_entry_v3_shadow':weak_v3,
                    'vwap_trend_mode_shadow':vwap_mode,
                    'smart_money_radar_shadow':smart_radar,
                    'six_role_council':council,
                    'market_regime_gate':regime_gate,
                    'primary_portfolio_eligible':regime_gate['primary_eligible'],
                    'book_observed_ms':book.get('observed_ms') if book else None,
                    'same_side_other_open_paper':same_side,'status':status,
                    'confidence_claim':'NONE_UNCALIBRATED_NOT_A_WIN_PROBABILITY',
                    'book_timing_note':'Book observed after close, cannot validate historic next-open fill',
                    'live_allowed':False})
    out.sort(key=lambda x:(x['quality_checks_passed'],x['symbol']),reverse=True)
    counts=dict(Counter(x['status'] for x in out))
    v2_counts=dict(Counter(x['entry_v2_shadow']['status'] for x in out))
    v3_counts=dict(Counter(x['weak_entry_v3_shadow']['status'] for x in out))
    vw_count=dict(Counter(x['vwap_trend_mode_shadow']['status'] for x in out
                          if x['strategy'] in (VWAP_LONG,VWAP_SHORT)))
    smr_count=dict(Counter(x['smart_money_radar_shadow']['status'] for x in out
                           if x['strategy'] in SMART_RADAR_TECH))
    council_counts=dict(Counter(x['six_role_council']['status'] for x in out))
    return {'status':'EXPERIMENTAL_SCREEN_NOT_A_TRADING_SIGNAL',
            'candidates_evaluated':len(out),
            'counts':counts,'entry_v2_shadow_counts':v2_counts,
            'weak_entry_v3_shadow_counts':v3_counts,
            'vwap_trend_mode_shadow_counts':vw_count,
            'smart_money_radar_shadow_counts':smr_count,
            'six_role_council_counts':council_counts,
            'market_regime_primary_counts':dict(Counter(
                x['market_regime_gate']['status'] for x in out)),
            'six_role_council_version':COUNCIL_VERSION,
            'six_role_council_live_allowed':False,
            'vwap_trend_mode_note':'BTC 4H EMA20 price and 3-bar slope, frozen pre-entry; shadow-only, never live.',
            'weak_entry_v3_note':'Frozen forward-only weak-family hypotheses, not approved signals.',
            'entry_v2_shadow_disclaimer':'Post-close, pre-future-open research label only; not proven profitable, never live.',
            'models_with_candidate':len(set(x['strategy'] for x in out)),
            'liquidity_scope':'Public book snapshots only on sampled instruments',
            'research_only':True,'all':out}
