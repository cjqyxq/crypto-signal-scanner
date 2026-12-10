"""Prospective BingX 4H PAPER control and two frozen WEAK SHORT filters.

Exactly mirrors the archived WEAK_BREAKDOWN_SHORT baseline conditions and
the two predeclared filter gates. Only completed native 4H OHLCV at the same
bar close are eligible. Entries handled by paper_journal AFTER notification,
at the next *future* bar OPEN, with 20bps adverse slippage EACH side.
These are observations, not execution claims or LIVE trading signals.
"""
from indicator_backtest import indicators
from math import isfinite

HOUR4=14_400_000
MIN_HISTORY=221
NAMES=(
  'WEAK_BREAKDOWN_RAW_SHORT_4H_PAPER',
  'WEAK_BREAKDOWN_ALT_TREND_SHORT_4H_PAPER',
  'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER'
)
HOLD_BARS=18
SLIPPAGE_EACH_SIDE=.002

def latest(symbol,marketdata):
    result=[]
    diag={name:'DATA_UNAVAILABLE' for name in NAMES}
    if symbol=='BTC':
        return result,diag
    btc=marketdata.get(('BTC','4h'))
    alt=marketdata.get((symbol,'4h'))
    if not btc or not alt:
        return result,diag
    if len(btc)<MIN_HISTORY or len(alt)<MIN_HISTORY:
        return result,{name:'INSUFFICIENT_OBSERVATIONS' for name in NAMES}
    bar=alt[-1];bbar=btc[-1]
    if bar['t']!=bbar['t']:
        return result,{name:'NATIVE_UNALIGNED' for name in NAMES}
    try:
        a=indicators(alt);b=indicators(btc)
        i=len(alt)-1;j=len(btc)-1
        price=bar['c'];btcprice=bbar['c']
        atr=a['atr'][i]
        if not atr or atr<=0 or price<=0 or btcprice<=0 or alt[i-6]['c']<=0 or btc[j-6]['c']<=0:
            return result,{name:'INSUFFICIENT_OBSERVATIONS' for name in NAMES}
        if not all(isfinite(x) for x in (price,btcprice,atr)):return result,diag
        v20=sum(x['v'] for x in alt[i-20:i])/20
        if v20<=0:return result,diag
        vr=bar['v']/v20
        rel=price/alt[i-6]['c']-btcprice/btc[j-6]['c']
        low20=min(x['l'] for x in alt[i-20:i])
        base=(btcprice<b['ema50'][j] and rel<=-.025
              and price<low20 and vr>=1.35)
        stop=price+1.6*atr
        take=price-2.5*(stop-price)
        dist=stop-price
        base=base and stop>price>take>0 and .004<=dist/price<=.15
        if not base:
            return result,{name:'CHECKED_NO_SIGNAL' for name in NAMES}
        alt_confirmed=(price<a['ema200'][i] and
                       a['adx'][i] is not None and a['adx'][i]>=20)
        not_exhausted=(vr>=1.7 and a['rsi'][i] is not None and
                       a['rsi'][i]>=30 and (bar['h']-bar['l'])/atr<=2.5)
        valid=(True,alt_confirmed,not_exhausted)
        for name,passed in zip(NAMES,valid):
            diag[name]='CANDIDATE' if passed else 'FILTER_REJECTED'
            if not passed:continue
            result.append({'symbol':symbol,'frame':'4h','source':'BingX',
                'strategy':name,'side':'SHORT',
                'signal_open_ms':int(bar['t']),
                'reference_close':price,'stop':stop,'take':take,
                'paper_slippage_each_side':SLIPPAGE_EACH_SIDE})
        return result,diag
    except (ValueError,TypeError,IndexError,ZeroDivisionError):
        return [],{name:'DATA_ERROR_NOT_CHECKED' for name in NAMES}
