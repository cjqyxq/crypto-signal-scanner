"""Four FROZEN top-trader-style PAPER strategies on native BingX 4H candles.

Research source: Top_Trader_Strategies_2026-11-16/backtest.py.
Signal at last completed 4H close; simulated entry at next bar OPEN, evaluated
only after that bar is fully completed. No live orders, no account/API keys.
Both BTC directional gates correspond to separate original 4H/BTC4H
research configurations; none met the reinforced LIVE robustness criteria.
"""
from math import isfinite

STEP=4*3600*1000
FEE=.0005
SLIPS=(.0005,.002,.005)
TARGET_CLOSED=30
COOLDOWN_MS=24*3600*1000
MAX_SIGNAL_AGE_MS=45*60*1000
MODELS={
 'TURTLE_SHORT_4H_55D_BEAR':{'family':'TURTLE','side':'SHORT','window':330,
                              'regime':-1,'exitwin':120,'target':None,
                              'research_reference':'TURTLE/4h/p330/SHORT/BTC4H'},
 'TURTLE_LONG_4H_20D_BULL':{'family':'TURTLE','side':'LONG','window':120,
                              'regime':1,'exitwin':60,'target':None,
                              'research_reference':'TURTLE/4h/p120/LONG/BTC4H'},
 'RETEST_LONG_4H_36_BULL':{'family':'RETEST','side':'LONG','window':36,
                           'regime':1,'target':2.,
                           'research_reference':'RETEST/4h/p36/LONG/BTC4H'},
 'SWEEP_SHORT_4H_36_BEAR':{'family':'SWEEP','side':'SHORT','window':36,
                           'regime':-1,'target':1.5,
                           'research_reference':'SWEEP/4h/p36/SHORT/BTC4H'},
}
FINAL={'closed','invalid','unverifiable'}
PER_MODEL_LIMIT=30

def ema(closes, period=200):
    if not closes:return []
    alpha=2./(period+1)
    values=[closes[0]]
    for x in closes[1:]:values.append(alpha*x+(1-alpha)*values[-1])
    return values

def atr14(rows):
    if len(rows)<14:return []
    tr=[]
    for i,b in enumerate(rows):
        prev=rows[i-1]['c'] if i else b['c']
        tr.append(max(b['h']-b['l'],abs(b['h']-prev),abs(b['l']-prev)))
    out=[None]*len(rows)
    out[13]=sum(tr[:14])/14
    for i in range(14,len(rows)):out[i]=(out[i-1]*13+tr[i])/14
    return out

def btc_regime(rows):
    if not rows or len(rows)<205:return 0
    values=ema([r['c'] for r in rows],200)
    c=rows[-1]['c']
    return (1 if c>values[-1] and values[-1]>values[-4] else
            -1 if c<values[-1] and values[-1]<values[-4] else 0)

def is_contiguous(rows):
    return bool(rows and all(rows[i]['t']-rows[i-1]['t']==STEP
                             for i in range(1,len(rows))))

def _avg_prev_volume(rows,i):
    if i<20:return None
    return sum(r['v'] for r in rows[i-20:i])/20

def _breakout(rows,i,win,atr):
    if i<win+15 or i<20:return None
    level=max(x['h'] for x in rows[i-win:i])
    v20=_avg_prev_volume(rows,i)
    b=rows[i]
    if not v20 or b['c']<=level or b['v']<1.2*v20:return None
    return (level,atr[i])

def _retest_signal(rows,atr):
    """Replay the historical breakout-then-first-confirmed-retest logic.

    In original backtest.py, all breakouts are visited in ascending order.
    If several setups confirm on the same current bar, the LAST one
    overwrites the stop. Search last 3 breakout candles in the same order.
    """
    j=len(rows)-1
    selected=None
    for i in range(max(0,j-3),j):
        raw=_breakout(rows,i,36,atr)
        if not raw:continue
        level,a0=raw
        if not a0 or not isfinite(a0) or a0<=0:continue
        for k in range(i+1,min(i+4,j+1)):
            b=rows[k]
            touched=(b['l']<=level+.25*a0 and b['h']>=level-.25*a0)
            confirmed=b['c']>level and b['c']>b['o']
            if touched and confirmed:
                if k==j:
                    stop=min(z['l'] for z in rows[i:j+1])-.2*atr[j]
                    selected=stop
                break
    return selected

def candidates(symbol,rows,btc_rows,now_ms):
    if (not rows or not btc_rows or len(rows)<350 or len(btc_rows)<205
        or not is_contiguous(rows) or not is_contiguous(btc_rows)):
        return []
    curr=rows[-1]
    if now_ms<curr['t']+STEP or now_ms-(curr['t']+STEP)>MAX_SIGNAL_AGE_MS:
        return []  # avoid stale alerts and retroactive entry assumptions
    # The BTC candle must be last completed at the same 4H boundary.
    if btc_rows[-1]['t']!=curr['t']:return []
    regime=btc_regime(btc_rows)
    if not regime:return []
    i=len(rows)-1
    ar=atr14(rows);a=ar[-1]
    if not a or a<=0 or not isfinite(a):return []
    cur=rows[-1]
    result=[]
    for model,rule in MODELS.items():
        if rule['regime']!=regime:continue
        fam=rule['family'];side=rule['side'];win=rule['window']
        stop=None
        if fam=='TURTLE':
            if side=='SHORT' and cur['c']<min(x['l'] for x in rows[i-win:i]):
                stop=cur['c']+2*a
            if side=='LONG' and cur['c']>max(x['h'] for x in rows[i-win:i]):
                stop=cur['c']-2*a
        elif fam=='RETEST':
            stop=_retest_signal(rows,ar)
        elif fam=='SWEEP':
            ceiling=max(x['h'] for x in rows[i-win:i])
            v20=_avg_prev_volume(rows,i)
            if (v20 and cur['h']>ceiling+.05*a and
                cur['c']<ceiling and cur['c']<cur['o'] and
                cur['v']>=1.2*v20 and abs(cur['c']-ceiling)<=1.5*a):
                stop=cur['h']+.15*a
        if stop is None or stop<=0 or not isfinite(stop):continue
        if (side=='SHORT' and stop<=cur['c'] or
            side=='LONG' and stop>=cur['c']):
            continue
        result.append({'id':f"{model}:{symbol}:{cur['t']}",
            'symbol':symbol,'strategy':model,'family':fam,'side':side,
            'frame':'4h','source':'BingX','signal_open_ms':cur['t'],
            'signal_close_ms':cur['t']+STEP,'signal_close':cur['c'],
            'atr14':a,'stop':stop,'take_rr':rule['target'],
            'regime_at_signal':'BTC_4H_BEAR' if regime==-1 else 'BTC_4H_BULL',
            'research_reference':rule['research_reference'],
            'historical_filter_note':rule.get('note')})
    return result

def register(log,setup):
    if (not setup or setup.get('strategy') not in MODELS or
        setup.get('source')!='BingX' or setup.get('frame')!='4h'):
        return False
    rows=log.setdefault('trades',[])
    if any(r['id']==setup['id'] for r in rows):return False
    model=setup['strategy'];sym=setup['symbol'];ts=setup['signal_open_ms']
    # Never let multiple simultaneous pending positions exceed the first
    # 30 eventual closed trades; invalid/unverifiable entries free a slot.
    eligible=sum(r['strategy']==model and r['status'] not in
                 ('invalid','unverifiable') for r in rows)
    if eligible>=PER_MODEL_LIMIT:
        return False
    group=[r for r in rows if r['strategy']==model and r['symbol']==sym]
    if any(r['status'] in ('pending_entry','open','exit_pending') for r in group):
        return False
    if any((r.get('exit_ms') is not None and 0<=ts+STEP-r['exit_ms']<=COOLDOWN_MS)
           for r in group):
        return False
    rows.append({**setup,'status':'pending_entry','last_processed_ms':ts,
                 'entry_open_ms':None,'entry_ref':None,'exit_ms':None,
                 'exit_raw':None,'take':None,'reason':None,'held_bars':0,
                 'net_r':None,'net_r_20bp':None,'net_r_50bp':None,
                 'target_closed':TARGET_CLOSED,'real_order':False})
    return True

def _close(tr,raw,when,reason):
    sign=1 if tr['side']=='LONG' else -1
    entry=tr['entry_ref']
    risk=abs(entry-tr['stop'])
    if risk<=0 or raw<=0:
        tr.update(status='invalid',reason='invalid_exit_or_risk')
        return
    values=[]
    for slip in SLIPS:
        e=entry*(1+sign*slip)
        x=raw*(1-sign*slip)
        r=(sign*(x-e)-FEE*(x+e))/risk
        values.append(round(r,6))
    tr.update(status='closed',exit_ms=when,exit_raw=raw,
              reason=reason,net_r=values[0],net_r_20bp=values[1],
              net_r_50bp=values[2])

def advance(log,market):
    """Old trades first; closed candles only, never speculative live fills."""
    for tr in log.get('trades',[]):
        if tr['status'] in FINAL:continue
        bars=market.get((tr['symbol'],'4h'))
        if not bars:continue
        step=STEP
        new=[(idx,b) for idx,b in enumerate(bars)
             if b['t']>tr['last_processed_ms']]
        if not new:
            if bars[0]['t']>tr['last_processed_ms']+step:
                tr.update(status='unverifiable',reason='history_rolled_out')
            continue
        for idx,b in new:
            if b['t']!=tr['last_processed_ms']+step:
                tr.update(status='unverifiable',reason='missing_closed_candle')
                break
            tr['last_processed_ms']=b['t']
            if tr['status']=='exit_pending':
                _close(tr,b['o'],b['t'],'channel_exit_next_open')
                break
            if tr['status']=='pending_entry':
                entry=b['o'];stop=tr['stop'];sgn=1 if tr['side']=='LONG' else -1
                risk=abs(entry-stop)
                if (entry<=0 or stop<=0 or risk/entry<.003 or risk/entry>.20
                    or (sgn==1 and stop>=entry) or (sgn==-1 and stop<=entry)):
                    tr.update(status='invalid',reason='untradeable_next_open')
                    break
                tp=(entry+sgn*tr['take_rr']*risk if tr['take_rr'] else None)
                if tp is not None and tp<=0:
                    tr.update(status='invalid',reason='invalid_take_profit')
                    break
                tr.update(status='open',entry_ref=entry,entry_open_ms=b['t'],
                          take=tp)
            if tr['status']!='open':break
            tr['held_bars']+=1
            sgn=1 if tr['side']=='LONG' else -1
            stop_hit=(b['l']<=tr['stop'] if sgn==1 else b['h']>=tr['stop'])
            tp=tr.get('take')
            tp_hit=(b['h']>=tp if sgn==1 else b['l']<=tp) if tp else False
            if stop_hit:
                raw=(min(b['o'],tr['stop']) if sgn==1
                     else max(b['o'],tr['stop']))
                _close(tr,raw,b['t']+step,
                       'stop_first_both_hit' if tp_hit else 'stop')
                break
            if tp_hit:
                _close(tr,tp,b['t']+step,'take_profit')
                break
            fam=tr['family']
            if fam=='TURTLE' and tr['held_bars']>1:
                n=MODELS[tr['strategy']]['exitwin']
                if idx>=n:
                    prev=bars[idx-n:idx]
                    channel_trigger=(b['c']<min(x['l'] for x in prev)
                        if sgn==1 else b['c']>max(x['h'] for x in prev))
                    if channel_trigger:
                        tr.update(status='exit_pending',
                                  channel_exit_signal_close_ms=b['t']+step)
            elif fam=='RETEST' and tr['held_bars']>=24:
                _close(tr,b['c'],b['t']+step,'timeout')
                break
            elif fam=='SWEEP' and tr['held_bars']>=12:
                _close(tr,b['c'],b['t']+step,'timeout')
                break

def summary(log):
    out={}
    for model in MODELS:
        rows=[r for r in log.get('trades',[]) if r['strategy']==model]
        closed=sorted((r for r in rows if r['status']=='closed'),
                      key=lambda x:x['exit_ms'])
        def tot(k):return round(sum(r[k] for r in closed),4)
        pos=sum(max(0,r['net_r_20bp']) for r in closed)
        neg=-sum(min(0,r['net_r_20bp']) for r in closed)
        eq=peak=dd=0.
        for r in closed:
            eq+=r['net_r_20bp'];peak=max(peak,eq);dd=max(dd,peak-eq)
        out[model]={'target_closed':TARGET_CLOSED,'registered':len(rows),
                    'closed':len(closed),
                    'pending':sum(r['status']=='pending_entry' for r in rows),
                    'open':sum(r['status'] in ('open','exit_pending') for r in rows),
                    'invalid':sum(r['status']=='invalid' for r in rows),
                    'unverifiable':sum(r['status']=='unverifiable' for r in rows),
                    'total_r_5bp':tot('net_r'),
                    'total_r_20bp':tot('net_r_20bp'),
                    'total_r_50bp':tot('net_r_50bp'),
                    'pf_20bp':round(pos/neg,3) if neg>0 else None,
                    'winrate_20bp_pct':round(
                        100*sum(r['net_r_20bp']>0 for r in closed)/len(closed),1)
                        if closed else None,
                    'max_closed_dd_r_20bp':round(dd,4),
                    'historical_filter_note':MODELS[model].get('note'),
                    'review_gate':('COLLECTING' if len(closed)<TARGET_CLOSED
                        else 'REVIEW_REQUIRED_POSITIVE_NOT_LIVE'
                        if tot('net_r_20bp')>0 and tot('net_r_50bp')>0
                        else 'REVIEW_REQUIRED_NO_STRESS_EDGE'),
                    'live_trading_enabled':False}
    return out
