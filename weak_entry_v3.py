"""Frozen SHADOW research gate for weak strategy families (not a trading filter).

V3 adds different entry-confirmation hypotheses per family, using ONLY
BingX OHLCV known at the candidate signal close. All raw PAPER candidates
and fills remain unchanged; no past closed trade is retroactively assigned V3.
Do not treat a PASS label as a win probability or LIVE permission.
"""

from math import isfinite

STEPS={'15m':900_000,'30m':1_800_000,'1h':3_600_000,'4h':14_400_000}
TARGETS={
 'EMA_PULLBACK_SHORT_1H':'BEAR_REJECTION',
 'BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H':'BEAR_REJECTION',
 'BOUNCE_RESISTANCE_CONFIRMED_PROXY_SHORT_1H':'BEAR_REJECTION',
 'BB_SQUEEZE_SHORT_1H':'BEAR_BREAKOUT',
 'MTF_ALIGNED_TREND_PROXY_SHORT_15M':'BEAR_MULTITF',
 'MTF_ALIGNED_TREND_PROXY_LONG_15M':'BULL_MULTITF',
 'WATCH_CONTINUATION_PROXY_SHORT_1H':'BEAR_RETEST',
 'WATCH_PHOENIX_NO_BTC_PROXY_LONG_1H':'PHOENIX_RECLAIM',
 'WATCH_PHOENIX_PROXY_LONG_1H':'PHOENIX_RECLAIM',
}
VERSION='WEAK_ENTRY_V3_SHADOW_PIT'


def _ema(seq,n=20):
    if len(seq)<n:return None
    out=seq[0]; a=2/(n+1)
    for v in seq[1:]:out+=a*(v-out)
    return out


def _bars(market,symbol,frame,close_ms):
    step=STEPS[frame]
    rows=[b for b in market.get((symbol,frame),[])
          if isinstance(b.get('t'),int) and b['t']+step<=close_ms]
    if len(rows)<35:return None
    rows=rows[-80:]
    if any(rows[i]['t']-rows[i-1]['t']!=step for i in range(1,len(rows))):
        return None
    if close_ms-(rows[-1]['t']+step)>step:return None
    return rows


def _atr14(rows):
    if len(rows)<15:return None
    tr=[max(rows[i]['h']-rows[i]['l'],
            abs(rows[i]['h']-rows[i-1]['c']),
            abs(rows[i]['l']-rows[i-1]['c']))
        for i in range(1,len(rows))]
    return sum(tr[-14:])/14


def evaluate(candidate,market):
    name=candidate.get('strategy')
    if name not in TARGETS:
        return {'status':'NOT_IN_WEAK_V3_SCOPE','version':VERSION}
    side=candidate.get('side')
    frame=candidate.get('frame')
    t=candidate.get('signal_open_ms')
    symbol=candidate.get('symbol')
    expected_side='LONG' if TARGETS[name].startswith(('BULL','PHOENIX')) else 'SHORT'
    if (candidate.get('source')!='BingX' or frame not in STEPS or
        side!=expected_side or not isinstance(t,int) or
        not isinstance(symbol,str)):
        return {'status':'UNVERIFIED_V3','version':VERSION,'reasons':['INVALID_METADATA']}
    close_ms=t+STEPS[frame]
    rows=_bars(market,symbol,frame,close_ms)
    h=_bars(market,symbol,'1h',close_ms)
    f=_bars(market,symbol,'4h',close_ms)
    btc=_bars(market,'BTC','4h',close_ms)
    if not all((rows,h,f,btc)) or rows[-1]['t']!=t:
        return {'status':'UNVERIFIED_V3','version':VERSION,
                'reasons':['MISSING_CONTIGUOUS_POINT_IN_TIME_OHLCV']}
    b=rows[-1]; a=_atr14(rows)
    if not a or a<=0 or not isfinite(a):
        return {'status':'UNVERIFIED_V3','version':VERSION,
                'reasons':['INVALID_ATR']}
    for x in (b['c'],candidate.get('reference_close'),candidate.get('stop')):
        if not isinstance(x,(int,float)) or not isfinite(x) or x<=0:
            return {'status':'UNVERIFIED_V3','version':VERSION,
                    'reasons':['INVALID_PRICE']}
    if abs(b['c']/candidate['reference_close']-1)>.005:
        return {'status':'UNVERIFIED_V3','version':VERSION,
                'reasons':['MISALIGNED_SIGNAL_REFERENCE']}
    family=TARGETS[name]
    reasons=[]
    sign=1 if side=='LONG' else -1
    h_closes=[z['c'] for z in h]
    f_closes=[z['c'] for z in f]
    btc_closes=[z['c'] for z in btc]
    c20=_ema([z['c'] for z in rows])
    h20=_ema(h_closes)
    h20_old=_ema(h_closes[:-3])
    f20=_ema(f_closes)
    btc20=_ema(btc_closes)
    if any(x is None for x in (c20,h20,h20_old,f20,btc20)):
        return {'status':'UNVERIFIED_V3','version':VERSION,
                'reasons':['INSUFFICIENT_TREND_DATA']}
    v20=sum(x['v'] for x in rows[-21:-1])/20
    if v20<=0:
        return {'status':'UNVERIFIED_V3','version':VERSION,
                'reasons':['NO_VOLUME_BENCHMARK']}
    vol=b['v']/v20
    if vol<1.2:
        reasons.append('VOLUME_BELOW_1_2X')
    risk=abs(b['c']-candidate['stop'])/b['c']
    if not .005<=risk<=.08:
        reasons.append('STOP_OUTSIDE_0_5_TO_8PCT')
    if b['h']-b['l']>2.5*a:
        reasons.append('EXHAUSTION_RANGE_OVER_2_5ATR')
    if sign*(b['c']-c20)>1.8*a:
        reasons.append('CHASING_OVER_1_8ATR_FROM_EMA20')

    is_btc_bear=btc[-1]['c']<btc20
    is_alt_bear=f[-1]['c']<f20
    is_alt_bull=f[-1]['c']>f20
    if family.startswith('BEAR'):
        if not is_btc_bear:reasons.append('BTC_4H_NOT_BEAR')
        if not is_alt_bear:reasons.append('ALT_4H_NOT_BEAR')
        if h20>=h20_old:reasons.append('1H_EMA20_NOT_FALLING')
        if h[-1]['c']>=h20:reasons.append('1H_NOT_BELOW_EMA20')
    elif family=='BULL_MULTITF':
        if is_btc_bear:reasons.append('BTC_4H_NOT_BULL')
        if not is_alt_bull:reasons.append('ALT_4H_NOT_BULL')
        if h20<=h20_old:reasons.append('1H_EMA20_NOT_RISING')
    elif family=='PHOENIX_RECLAIM':
        if is_btc_bear:reasons.append('BTC_4H_NOT_BULL')
        if not (h[-1]['c']>h20 and h[-2]['c']>h20 and
                h[-1]['l']>=min(x['l'] for x in h[-5:-1])):
            reasons.append('NO_TWO_BAR_1H_RECLAIM_HIGHER_LOW')

    if family=='BEAR_REJECTION':
        if not (h[-1]['c']<h[-2]['l'] and h[-1]['c']<h[-1]['o']):
            reasons.append('NO_CONFIRMED_1H_REJECTION')
    elif family=='BEAR_BREAKOUT':
        if not (h[-1]['c']<min(x['l'] for x in h[-9:-1]) and
                h[-1]['v']>sum(x['v'] for x in h[-21:-1])/20*1.2):
            reasons.append('NO_CONFIRMED_1H_BREAK_VOLUME')
    elif family=='BEAR_MULTITF':
        if not (h[-1]['c']<h[-2]['c'] and
                b['c']<min(x['l'] for x in rows[-4:-1])):
            reasons.append('NO_1H_AND_15M_FOLLOWTHROUGH')
    elif family=='BULL_MULTITF':
        if not (h[-1]['c']>h[-2]['c'] and
                b['c']>max(x['h'] for x in rows[-4:-1])):
            reasons.append('NO_1H_AND_15M_FOLLOWTHROUGH')
    elif family=='BEAR_RETEST':
        # Avoid initiating a fresh short directly after an untested plunge.
        # Historical evidence does NOT establish this as a profitable rule.
        retested=any(x['h']>=h20*.995 and x['c']<h20
                     for x in h[-5:-1])
        if not retested:reasons.append('NO_PRIOR_1H_RETEST_TO_EMA20')
        if not h[-1]['c']<min(x['l'] for x in h[-4:-1]):
            reasons.append('NO_1H_BREAKDOWN_AFTER_RETEST')
    return {'status':'REJECT_SHADOW_V3' if reasons else 'PASS_SHADOW_V3',
            'version':VERSION,'reasons':reasons,
            'hypothesis_family':family,'signal_close_ms':close_ms,
            'volume_ratio':round(vol,3),'stop_distance_pct':round(risk*100,3),
            'no_future_candles':True,'no_live_orders':True}
