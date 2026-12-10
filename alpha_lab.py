"""Four read-only research arms: 4h impulse precursors, failed PAPER setups,
point-in-time BTC regimes, and execution-cost/delay stress.

NO fitted or live signals. Historic impulse labels require four FUTURE closed
hourly candles and are NEVER fed back into candidate generation. Separate
prospective labels are first registered without future candles, then resolved.
"""
from collections import Counter, defaultdict
from math import isfinite
from statistics import median

HOUR=3_600_000
FUTURE_BARS=4
MOVE_THRESHOLD=.05
CORE=('BTC','ETH','SOL','XRP','DOGE','ADA','TRX','AVAX','LINK',
      'NEAR','SUI','AAVE','ARB','OP','SEI','INJ','RUNE','DOT')
PATTERNS=('VOLUME_SPIKE','RELATIVE_STRENGTH','BREAKOUT_VOLUME',
          'BREAKDOWN_VOLUME','COMPRESSION')
OUTCOME_LIMIT=4000
PENDING_LIMIT=1500
MIN_COHORT=30

def _ema20(prices):
    if len(prices)<20:return None
    v=prices[0];a=2/21
    for p in prices[1:]:v+=a*(p-v)
    return v

def _features(rows,i,btc_hourly):
    """Only index i and its earlier already closed 1H bars are consulted."""
    if i<21 or i>=len(rows):return None
    p=rows[i]
    previous=rows[i-20:i]
    if p['c']<=0:return None
    avg_volume=sum(r['v'] for r in previous)/20
    if avg_volume<=0:return None
    volume_ratio=p['v']/avg_volume
    prior4=rows[i-4]['c']
    btc_current=btc_hourly.get(p['t'])
    btc_past=btc_hourly.get(p['t']-4*HOUR)
    relative=None
    if prior4>0 and btc_current and btc_past and btc_past>0:
        relative=p['c']/prior4 - btc_current/btc_past
    ranges=[(r['h']-r['l'])/r['c'] for r in rows[i-5:i] if r['c']>0]
    calm=len(ranges)==5 and sum(ranges)/5<=.012
    flags={
        'VOLUME_SPIKE':volume_ratio>=1.5,
        'RELATIVE_STRENGTH':relative is not None and relative>=.015,
        'BREAKOUT_VOLUME':p['c']>max(r['h'] for r in previous) and volume_ratio>=1.2,
        'BREAKDOWN_VOLUME':p['c']<min(r['l'] for r in previous) and volume_ratio>=1.2,
        'COMPRESSION':calm
    }
    return {'flags':flags,'volume_ratio':round(volume_ratio,4),
            'relative_to_btc_4h':round(relative,5) if relative is not None else None}

def _label(future_ret):
    if future_ret>=MOVE_THRESHOLD:return 'UP_5PCT'
    if future_ret<=-MOVE_THRESHOLD:return 'DOWN_5PCT'
    return 'OTHER'

def _rate(items):
    n=len(items)
    up=sum(x['label']=='UP_5PCT' for x in items)
    down=sum(x['label']=='DOWN_5PCT' for x in items)
    return {'n':n,'up_5pct_count':up,'down_5pct_count':down,
            'up_5pct_rate_pct':round(100*up/n,2) if n else None,
            'down_5pct_rate_pct':round(100*down/n,2) if n else None,
            'avg_forward_4h_pct':round(100*sum(x['return'] for x in items)/n,3) if n else None}

def retrospective_impulses(market):
    """Temporal holdout is exploratory, NOT independent prospective validation."""
    btc={r['t']:r['c'] for r in market.get(('BTC','1h'),[])}
    examples=[]
    seen_symbols=set()
    for (sym,frame),rows in market.items():
        if frame!='1h' or len(rows)<60:continue
        seen_symbols.add(sym)
        # Four-hour spaced anchors prevent a given symbol sharing most of the
        # same outcome bars. Across symbols observations remain correlated.
        for i in range(24,len(rows)-FUTURE_BARS,FUTURE_BARS):
            feat=_features(rows,i,btc)
            if feat is None or rows[i]['c']<=0:continue
            t=rows[i]['t']
            outcome=rows[i+FUTURE_BARS]['c']/rows[i]['c']-1
            if not isfinite(outcome):continue
            examples.append({'t':t,'symbol':sym,'label':_label(outcome),
                             'return':outcome,'flags':feat['flags']})
    if not examples:
        return {'status':'INSUFFICIENT_NATIVE_1H_HISTORY','instruments':0,
                'sampled_anchors':0,'patterns':{}}
    # One global UTC cutoff for all symbols, with 4-hour purge at boundary.
    times=sorted({e['t'] for e in examples})
    cutoff=times[max(0,int(.7*len(times))-1)]
    train=[e for e in examples if e['t']<cutoff-FUTURE_BARS*HOUR]
    holdout=[e for e in examples if e['t']>=cutoff]
    patterns={}
    for name in PATTERNS:
        tr=[e for e in train if e['flags'][name]]
        te=[e for e in holdout if e['flags'][name]]
        controls=[e for e in holdout if not e['flags'][name]]
        patterns[name]={'discovery':_rate(tr),'holdout':_rate(te),
                        'holdout_control':_rate(controls),
                        'review_gate':('INSUFFICIENT_HOLDOUT' if min(len(te),len(controls))<MIN_COHORT
                                       else 'EXPLORATORY_REVIEW_ONLY')}
    return {'status':'RETROSPECTIVE_TIME_SPLIT_NOT_PROSPECTIVE_PROOF',
            'source':'BingX closed 1H only','instruments':len(seen_symbols),
            'sampled_anchors':len(examples),
            'label':'close-to-close 4h +5%/-5%, not executable PnL',
            'cutoff_utc_ms':cutoff,'purge_hours':FUTURE_BARS,
            'discovery':_rate(train),'holdout':_rate(holdout),
            'patterns':patterns,'survivorship_bias':'CURRENT_SELECTED_CONTRACTS_ONLY',
            'independence_note':'Cross-coin and within-regime samples are correlated',
            'never_auto_trade':True}

def prospective_impulses(market,state,now_ms,symbols=CORE):
    """Freeze observed signals before their 4h horizon; labels arrive later.

    Only stable fixed-priority instruments participate to minimize rotating
    symbol gaps. All anchors (incl. NO pattern) form the unbiased control.
    """
    pending=state.setdefault('alpha_impulse_pending',[])
    results=state.setdefault('alpha_impulse_outcomes',[])
    btc={r['t']:r['c'] for r in market.get(('BTC','1h'),[])}
    if not isinstance(pending,list):pending=[]
    if not isinstance(results,list):results=[]
    retained=[];closed_now=0;expired_now=0
    for item in pending:
        t=item.get('anchor_open_ms')
        sym=item.get('symbol')
        rows=market.get((sym,'1h'))
        goal=t+FUTURE_BARS*HOUR if isinstance(t,int) else None
        # Resolve only if the future required candle is fully closed.
        future=next((r for r in rows if r['t']==goal),None) if rows and goal else None
        if future and future['t']+HOUR<=now_ms:
            ret=future['c']/item['anchor_close']-1
            if isfinite(ret):
                results.append({**item,'outcome_close_ms':future['t']+HOUR,
                                'forward_4h_return':round(ret,7),
                                'label':_label(ret),'status':'RESOLVED'})
                closed_now+=1
            continue
        if now_ms-item.get('detected_at_ms',now_ms)>48*HOUR:
            results.append({**item,'label':None,'status':'UNVERIFIABLE_NO_CONTIGUOUS_NATIVE_FUTURE'})
            expired_now+=1
            continue
        retained.append(item)
    used_ids={z['id'] for z in retained+results if isinstance(z,dict) and 'id' in z}
    registered=0
    for symbol in symbols:
        rows=market.get((symbol,'1h'))
        if not rows or len(rows)<26:continue
        i=len(rows)-1;r=rows[i]
        close_ms=r['t']+HOUR
        if now_ms<close_ms or now_ms-close_ms>=HOUR:
            continue
        key=f'{symbol}:1h:{r["t"]}'
        if key in used_ids:continue
        feat=_features(rows,i,btc)
        if feat is None:continue
        retained.append({'id':key,'symbol':symbol,'anchor_open_ms':r['t'],
                         'signal_close_ms':close_ms,'detected_at_ms':now_ms,
                         'anchor_close':r['c'],'features':feat,
                         'source':'BingX','timeframe':'1h',
                         'status':'PENDING_FUTURE_4H_CLOSE'})
        used_ids.add(key);registered+=1
    state['alpha_impulse_pending']=retained[-PENDING_LIMIT:]
    state['alpha_impulse_outcomes']=results[-OUTCOME_LIMIT:]
    valid=[x for x in results if x.get('status')=='RESOLVED']
    by_pattern={}
    for name in PATTERNS:
        group=[{'label':z['label'],'return':z['forward_4h_return']}
               for z in valid if z['features']['flags'][name]]
        control=[{'label':z['label'],'return':z['forward_4h_return']}
                 for z in valid if not z['features']['flags'][name]]
        by_pattern[name]={'signals':_rate(group),'controls':_rate(control),
                          'review_gate':('REVIEW_ONLY_NOT_LIVE' if min(len(group),len(control))>=MIN_COHORT
                                         else 'INSUFFICIENT_PROSPECTIVE_SAMPLE')}
    return {'status':'PROSPECTIVE_OBSERVATIONS_NOT_TRADES',
            'fixed_instruments':list(symbols),'registered_this_cycle':registered,
            'resolved_this_cycle':closed_now,'unverifiable_this_cycle':expired_now,
            'pending_count':len(state['alpha_impulse_pending']),
            'resolved_total':len(valid),
            'unverifiable_total':sum(x.get('status')!='RESOLVED' for x in results),
            'all_anchors_including_controls':True,'lookahead_used_for_registration':False,
            'patterns':by_pattern,'live_allowed':False}

def failing_setups(journal):
    trades=journal.get('trades',[]) if isinstance(journal,dict) else []
    result={};combined=Counter()
    for name in sorted({x.get('strategy') for x in trades if x.get('strategy')}):
        rows=[x for x in trades if x.get('strategy')==name]
        closed=[x for x in rows if x.get('status')=='closed' and isinstance(x.get('net_r'),(int,float))]
        losing=[x for x in closed if x['net_r']<0]
        reasons=Counter(x.get('reason','UNKNOWN') for x in losing)
        combined.update(reasons)
        legacy=sum(x.get('entry_policy')!='OBSERVED_NEXT_FUTURE_OPEN' for x in closed)
        result[name]={'closed':len(closed),'losing':len(losing),
                      'loss_reasons':dict(reasons),
                      'loss_r_sum':round(sum(x['net_r'] for x in losing),4),
                      'legacy_unverified_entry':legacy,
                      'future_observed_entry':len(closed)-legacy,
                      'early_warning':'NEGATIVE_EXPLORATORY_SAMPLE' if
                          len(closed)>=10 and sum(x['net_r'] for x in closed)<0 else
                          'NOT_ENOUGH_EVIDENCE'}
    return {'status':'DESCRIPTIVE_PAPER_ERROR_AUDIT_NOT_CAUSAL_PROOF',
            'total_closed':sum(x['closed'] for x in result.values()),
            'failure_reason_counts':dict(combined),'by_model':result,
            'no_automatic_rule_optimization':True}

def regime_audit(market,journal):
    btc=market.get(('BTC','4h'),[])
    indexed=[]
    for i,r in enumerate(btc):
        ref=_ema20([z['c'] for z in btc[:i+1]]) if i>=19 else None
        if ref is None:continue
        delta=r['c']/ref-1
        label='SIDEWAYS' if abs(delta)<.005 else 'BULL' if delta>0 else 'BEAR'
        indexed.append((r['t']+4*HOUR,label))
    by=defaultdict(list);unknown=0
    for item in journal.get('trades',[]):
        if item.get('status')!='closed' or not isinstance(item.get('net_r'),(int,float)):
            continue
        frame=item.get('frame');t=item.get('signal_open_ms')
        steps={'15m':900000,'30m':1800000,'1h':HOUR,'4h':4*HOUR}
        if not isinstance(t,int) or frame not in steps:
            unknown+=1;continue
        signal_close=t+steps[frame]
        known=[label for close,label in indexed if close<=signal_close]
        if not known:
            unknown+=1;continue
        by[(item['strategy'],known[-1])].append(item)
    out={}
    for (model,regime),rows in by.items():
        stats=out.setdefault(model,{})
        n=len(rows);net=sum(x['net_r'] for x in rows)
        stats[regime]={'closed':n,'net_r':round(net,4),
                       'mean_net_r':round(net/n,4),
                       'review_gate':'INSUFFICIENT_REGIME_SAMPLE' if n<MIN_COHORT else 'REVIEW_ONLY'}
    return {'status':'PIT_BTC_4H_EMA20_OBSERVATIONAL','by_model':out,
            'unknown_old_or_unavailable_regime':unknown,
            'method':'BTC 4H closes at or before candidate signal close',
            'threshold_sideways_pct':.5,'live_allowed':False}

def execution_stress(journal):
    trades=journal.get('trades',[])
    by=defaultdict(list)
    lag=[];open_lag=[];legacy=0
    for r in trades:
        model=r.get('strategy','UNKNOWN')
        if r.get('entry_policy')!='OBSERVED_NEXT_FUTURE_OPEN':
            legacy+=1
            continue
        frame=r.get('frame')
        step={'15m':900000,'30m':1800000,'1h':HOUR,'4h':4*HOUR}.get(frame)
        t=r.get('signal_open_ms');obs=r.get('registered_at_ms')
        if step and isinstance(t,int) and isinstance(obs,int):
            lag.append((obs-(t+step))/1000)
        ent_time=r.get('entry_ms')
        if step and isinstance(ent_time,int) and isinstance(t,int):
            open_lag.append((ent_time-(t+step))/60000)
        if r.get('status')=='closed' and all(isinstance(r.get(x),(float,int))
                                              for x in ('entry','exit','stop','net_r')):
            by[model].append(r)
    out={}
    for model,rows in sorted(by.items()):
        n=len(rows);baseline=sum(z['net_r'] for z in rows)
        stress={}
        for extra_bps_per_side in (15,50):
            penalty=sum((extra_bps_per_side/10000)*
                        (z['entry']+z['exit'])/abs(z['entry']-z['stop'])
                        for z in rows if abs(z['entry']-z['stop'])>0)
            stress[str(extra_bps_per_side)+'bps_extra_each_side_net_r']=round(baseline-penalty,4)
        out[model]={'closed':n,'baseline_net_r':round(baseline,4),
                    'stress':stress,'review_gate':'INSUFFICIENT_EXECUTION_SAMPLE' if n<MIN_COHORT else 'REVIEW_ONLY'}
    return {'status':'HYPOTHETICAL_DELAY_AND_COST_STRESS_NOT_REAL_FILLS',
            'legacy_trades_excluded':legacy,
            'timestamped_entries':len(trades)-legacy,
            'closed_timestamped_trades':sum(len(v) for v in by.values()),
            'median_signal_detection_delay_sec':round(median(lag),1) if lag else None,
            'median_entry_lag_after_signal_close_min':round(median(open_lag),2) if open_lag else None,
            'extra_spread_slippage_stress_bps_each_side':[15,50],
            'excludes_funding_and_market_impact':True,
            'book_snapshot_not_fill_proof':True,
            'by_model':out,'live_allowed':False}

def evaluate_all(market,journal,state,now_ms):
    return {
        'status':'FOUR_RESEARCH_ARMS_PAPER_ONLY',
        'impulse_precursors_retrospective':retrospective_impulses(market),
        'impulse_precursors_prospective':prospective_impulses(market,state,now_ms),
        'losing_trades':failing_setups(journal),
        'btc_regime_performance':regime_audit(market,journal),
        'execution_delay_and_costs':execution_stress(journal),
        'next_gate':'Independent prospective cohorts + costs; no automatic live deployment',
        'live_enabled':False}
