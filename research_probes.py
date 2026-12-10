"""Additional prospective BingX-only research probes.
These are NEW proxies, not reconstructed profitable historical rules.
No brokerage calls, no live orders. Only completed native OHLCV.
"""
from math import isfinite

HOUR = 3600000
NAMES = (
    'LEADER_RELATIVE_STRENGTH_PROXY_LONG_1H',
    'BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H',
    'BOUNCE_RESISTANCE_CONFIRMED_PROXY_SHORT_1H',
    'MTF_ALIGNED_TREND_PROXY_LONG_15M',
    'MTF_ALIGNED_TREND_PROXY_SHORT_15M',
)

def ema(bars, period):
    if not bars:return None
    alpha=2/(period+1)
    v=bars[0]['c']
    for b in bars[1:]: v=alpha*b['c']+(1-alpha)*v
    return v

def atr(bars):
    if len(bars)<14:return None
    val=None
    for i,b in enumerate(bars):
        p=bars[i-1]['c'] if i else b['c']
        t=max(b['h']-b['l'],abs(b['h']-p),abs(b['l']-p))
        val=t if val is None else (val*13+t)/14
    return val

def _candidate(name,symbol,frame,bars,side,sl_mult=1.5,rr=1.5):
    a=atr(bars)
    if not a or not isfinite(a):return None
    c=bars[-1]['c']; risk=a*sl_mult
    if not (.003<=risk/c<=.20):return None
    stop=c-risk if side=='LONG' else c+risk
    take=c+rr*risk if side=='LONG' else c-rr*risk
    if min(stop,take)<=0:return None
    return dict(strategy=name,symbol=symbol,source='BingX',
                frame=frame,side=side,signal_open_ms=bars[-1]['t'],
                reference_close=c,stop=stop,take=take)

def latest(symbol,marketdata):
    """Independent 1H models + a 15m multi-timeframe alignment experiment.
    Return (setups, model_statuses); no future-bar checks or synthetic BingX candles.
    """
    result=[]; statuses={}
    h=marketdata.get((symbol,'1h'))
    btc=marketdata.get(('BTC','1h'))
    eth=marketdata.get(('ETH','1h'))
    f=marketdata.get((symbol,'4h'))
    base=['LEADER_RELATIVE_STRENGTH_PROXY_LONG_1H',
          'BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H',
          'BOUNCE_RESISTANCE_CONFIRMED_PROXY_SHORT_1H']
    for name in base:statuses[name]='NATIVE_1H_DATA_MISSING'
    if h and len(h)>=100 and f and len(f)>=25:
        last=h[-1]
        closes=[x['c'] for x in h]
        average=sum(x['v'] for x in h[-21:-1])/20
        volume=last['v']/average if average>0 else 0
        # A cross-asset relative strength experiment, not original "Leader Growth".
        if btc and eth and len(btc)>=30 and len(eth)>=30 and symbol not in ('BTC','ETH'):
            statuses[base[0]]='CHECKED_NO_SIGNAL'
            # Compare matching hourly timestamps to avoid stale/misaligned peers.
            cutoff=h[-1]['t']
            by_b={x['t']:x for x in btc}
            by_e={x['t']:x for x in eth}
            if cutoff in by_b and cutoff in by_e and h[-25]['t'] in by_b and h[-25]['t'] in by_e:
                sr=h[-1]['c']/h[-25]['c']-1
                br=by_b[cutoff]['c']/by_b[h[-25]['t']]['c']-1
                er=by_e[cutoff]['c']/by_e[h[-25]['t']]['c']-1
                strong=sr>max(br,er)+.03 and sr>0
                breakout=last['c']>max(b['h'] for b in h[-13:-1])
                trend=last['c']>ema(h[-100:],50) and last['c']>last['o']
                btc_bull=btc[-1]['c']>ema(btc[-100:],50) if len(btc)>=100 else False
                if strong and breakout and trend and btc_bull and volume>=1.2:
                    z=_candidate(base[0],symbol,'1h',h,'LONG')
                    if z:result.append(z);statuses[base[0]]='CANDIDATE'
            else:statuses[base[0]]='PEER_CANDLE_TIMES_UNALIGNED'
        # Test bear-trend pullback to EMA20, following a recent >=5% decline.
        statuses[base[1]]=statuses[base[2]]='CHECKED_NO_SIGNAL'
        bear=f[-1]['c']<ema(f,20) and ema(f[-24:],20)<ema(f[-25:-1],20)
        drop=h[-1]['c']/h[-73]['c']-1 if len(h)>73 else 0
        recent_min=min(x['l'] for x in h[-25:])
        rebound=max(x['h'] for x in h[-9:-1])/recent_min-1 if recent_min>0 else 0
        near_ema=abs(last['h']/ema(h,20)-1)<.02
        bearish=last['c']<last['o']
        if bear and drop<=-.05 and rebound>=.02 and near_ema and bearish:
            early=last['h']>max(x['h'] for x in h[-4:-1]) or last['h']>=ema(h,20)
            confirmed=last['c']<min(x['l'] for x in h[-4:-1]) and volume>=1.2
            if early:
                z=_candidate(base[1],symbol,'1h',h,'SHORT')
                if z:result.append(z);statuses[base[1]]='CANDIDATE'
            if confirmed:
                z=_candidate(base[2],symbol,'1h',h,'SHORT')
                if z:result.append(z);statuses[base[2]]='CANDIDATE'
    # Separate 15m/1H/4H alignment diagnostic, not a proven market pattern.
    q=marketdata.get((symbol,'15m'))
    for side in ('LONG','SHORT'):
        name='MTF_ALIGNED_TREND_PROXY_'+side+'_15M'
        statuses[name]='NATIVE_MULTI_TF_DATA_MISSING'
        if not q or not h or not f or len(q)<100 or len(h)<60 or len(f)<60:continue
        if not (q[-1]['t']+900000>=h[-1]['t']+HOUR and q[-1]['t']+900000>=f[-1]['t']+4*HOUR):continue
        statuses[name]='CHECKED_NO_SIGNAL'
        sign=1 if side=='LONG' else -1
        aligned=all(sign*(z[-1]['c']-ema(z,20))>0 for z in (q,h,f))
        # Constrain: last 15m bar breakout, volume confirmation.
        v20=sum(b['v'] for b in q[-21:-1])/20
        momentum=sign*(q[-1]['c']-q[-1]['o'])>0 and q[-1]['v']>=1.2*v20 if v20>0 else False
        threshold=max(x['h'] for x in q[-5:-1]) if side=='LONG' else min(x['l'] for x in q[-5:-1])
        breakout=sign*(q[-1]['c']-threshold)>0
        if aligned and momentum and breakout:
            z=_candidate(name,symbol,'15m',q,side)
            if z:result.append(z);statuses[name]='CANDIDATE'
    return result,statuses
