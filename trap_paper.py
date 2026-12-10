"""NEAR −10%/72h limit-trap prospective PAPER experiment.

Frozen 2026-11-16 native BingX research candidate:
1h threshold first cross; buy at close−1 ATR, SL−1 ATR below limit,
TP+1.5 ATR above limit, expire after three subsequent CLOSED 1h candles.
No real limit orders; OHLC cannot establish actual passive fill priority.
"""
HOUR=3600000
FEE=.0005
SLIP=.0005
STRATEGY='NEAR_TRAP_LONG_10PCT_72H_1ATR'
FINAL={'closed','expired','unverifiable','invalid'}


def _atr_at(rows,n=14):
    val=None
    for i,b in enumerate(rows):
        prev=rows[i-1]['c'] if i else b['c']
        tr=max(b['h']-b['l'],abs(b['h']-prev),abs(b['l']-prev))
        val=tr if val is None else ((n-1)*val+tr)/n
    return val


def candidate(symbol, bars):
    if symbol!='NEAR' or len(bars)<220:return None
    if any(bars[i]['t']-bars[i-1]['t']!=HOUR for i in range(1,len(bars))):return None
    a=bars[-1]['c']/bars[-73]['c']-1
    prev=bars[-2]['c']/bars[-74]['c']-1
    if not (a<=-.10 and prev>-.10):return None
    av=_atr_at(bars)
    px=bars[-1]['c'];limit=px-av;stop=limit-av;take=limit+1.5*av
    if min(px,limit,stop,take)<=0 or not (.003<=av/limit<=.25):return None
    return {'symbol':symbol,'source':'BingX','strategy':STRATEGY,
            'frame':'1h','side':'LONG','signal_open_ms':bars[-1]['t'],
            'signal_close':px,'limit':limit,'stop':stop,'take':take,
            'atr14':av,'close_72h_drop_pct':round(-a*100,2)}


def register(log,setup):
    if not setup or setup.get('strategy')!=STRATEGY or setup.get('source')!='BingX':
        return False
    rows=log.setdefault('trades',[])
    if any(t['status'] in ('pending','open') for t in rows):
        return False
    t=setup['signal_open_ms']
    if any(t-r['signal_open_ms']<24*HOUR for r in rows
           if t>=r['signal_open_ms']):
        return False
    if any(r['signal_open_ms']==t for r in rows):return False
    rows.append({**setup,'id':f"NEAR:1h:{STRATEGY}:{t}",'status':'pending',
                 'last_processed_ms':t,'pending_bars':0,'held_bars':0,
                 'entry':None,'entry_ms':None,'exit':None,'exit_ms':None,
                 'net_r':None,'reason':None,'fee_each_side':FEE,
                 'slippage_each_side':SLIP})
    return True


def _close(r,b,raw,reason):
    ent=r['entry'];ex=raw*(1-SLIP)
    planned_risk=r['limit']-r['stop']
    if planned_risk<=0:
        r.update(status='invalid',reason='invalid_risk');return
    pnl=(ex-ent)-FEE*(ent+ex)
    r.update(status='closed',exit_ms=b['t']+HOUR,exit=ex,
             exit_raw_price=raw,
             reason=reason,net_r=round(pnl/planned_risk,6))


def advance(log, market):
    # Correct display-only percentage from pre-fix journals: old = new + 100.
    # This does not alter entry, SL, TP, risk or modeled PnL.
    for row in log.get('trades',[]):
        pct=row.get('close_72h_drop_pct')
        if isinstance(pct,(int,float)) and 100<pct<200:
            row['close_72h_drop_pct']=round(pct-100,2)
    bars=market.get(('NEAR','1h'))
    if not bars:return
    for r in log.get('trades',[]):
        if r['status'] in FINAL:continue
        candidates=[b for b in bars if b['t']>r['last_processed_ms']]
        if not candidates:
            if r['last_processed_ms']+HOUR<bars[0]['t']:
                r.update(status='unverifiable',reason='history_unavailable')
            continue
        for b in candidates:
            if b['t']!=r['last_processed_ms']+HOUR:
                r.update(status='unverifiable',reason='candle_gap');break
            r['last_processed_ms']=b['t']
            if r['status']=='pending':
                r['pending_bars']+=1
                if b['l']<=r['limit']:
                    # Virtual OHLC touch ONLY; this is NOT proof a passive
                    # limit order would have filled in BingX order queue.
                    atr=r.get('atr14',0)
                    deep_cross=bool(atr>0 and b['l']<=r['limit']-.1*atr)
                    ent=r['limit']*(1+SLIP)
                    r.update(status='open',entry=ent,entry_ms=b['t'],
                             fill_evidence='OHLC_TOUCH_NOT_LIVE_FILL',
                             deep_cross_0_1atr=deep_cross,
                             touch_candle_low=b['l'])
                elif r['pending_bars']>=3:
                    r.update(status='expired',reason='not_filled_in_three_bars')
                    break
                else:continue
            if r['status']!='open':break
            r['held_bars']+=1
            stop=b['l']<=r['stop']
            take=b['h']>=r['take']
            if stop:
                raw=min(b['o'],r['stop'])
                _close(r,b,raw,'both_stop_first' if take else 'stop');break
            if take:
                _close(r,b,r['take'],'take');break
            if r['held_bars']>=12:
                _close(r,b,b['c'],'timeout');break


def summary(log):
    rows=log.get('trades',[])
    closed=[x for x in rows if x['status']=='closed']
    gross=sum(x['net_r'] for x in closed if x['net_r']>0)
    loss=-sum(x['net_r'] for x in closed if x['net_r']<0)
    wins=sum(x['net_r']>0 for x in closed)
    return {'strategy':STRATEGY,'registered':len(rows),'closed':len(closed),
            'pending':sum(x['status']=='pending' for x in rows),
            'open':sum(x['status']=='open' for x in rows),
            'expired':sum(x['status']=='expired' for x in rows),
            'unverifiable':sum(x['status']=='unverifiable' for x in rows),
            'net_r':round(sum(x['net_r'] for x in closed),4),
            'profit_factor':round(gross/loss,3) if loss else None,
            'win_rate_pct':round(100*wins/len(closed),1) if closed else None,
            'model_limit_touches':sum(r.get('fill_evidence')=='OHLC_TOUCH_NOT_LIVE_FILL'
                                      for r in rows),
            'deep_cross_0_1atr':sum(r.get('deep_cross_0_1atr',False) for r in rows),
            'quality_snapshot_passes':sum(r.get('book_quality_at_signal')==
                                           'SNAPSHOT_PASS_NOT_FILL_PROOF' for r in rows),
            'estimated_actual_fill_probability':None,
            'paper_only':True,'target_closed':30}
