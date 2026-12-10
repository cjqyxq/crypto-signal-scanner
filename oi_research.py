"""BingX public OI research, point-in-time safe prospective screening.
OI is total contracts, NOT identifiable whale flow or buyer/seller identity.
Samples collected during a candle can be used at its close, not earlier.
"""
from math import isfinite
HOUR=3600000
MODELS=('OI_PRICE_EXPANSION_PROXY_LONG_1H',
        'OI_PRICE_EXPANSION_PROXY_SHORT_1H',
        'OI_SHORT_SQUEEZE_PROXY_LONG_1H')
CORE=('BTC','ETH','SOL','XRP','DOGE','AVAX','LINK','SUI','NEAR','OP','AAVE','SEI')
def parse(payload,symbol,now_ms):
    if not isinstance(payload,dict) or str(payload.get('code',0)) not in ('0','00000'):
        raise ValueError('BingX OI API returned error')
    data=payload.get('data')
    if not isinstance(data,dict) or data.get('symbol')!=symbol+'-USDT':
        raise ValueError('invalid BingX OI symbol/response')
    amount=float(data['openInterest'])
    event=int(data['time'])
    if not isfinite(amount) or amount<=0 or event<=0 or event>now_ms+15000 or now_ms-event>5*60*1000:
        raise ValueError('invalid or stale BingX OI')
    return {'observed_ms':now_ms,'exchange_ms':event,'open_interest_base':amount,'source':'BingX'}
def record(state,symbol,sample,now_ms):
    store=state.setdefault('oi_history',{})
    rows=store.setdefault(symbol,[])
    if rows and sample['exchange_ms']<=rows[-1]['exchange_ms']:
        return False
    rows.append(sample)
    store[symbol]=[r for r in rows if r['observed_ms']>=now_ms-3*HOUR][-20:]
    return True
def evaluate(symbol,market,state,make):
    checks={model:'INSUFFICIENT_OBSERVATIONS' for model in MODELS}
    h=market.get((symbol,'1h'))
    rows=state.get('oi_history',{}).get(symbol,[])
    if not h or len(h)<25 or len(rows)<2:
        return [],checks
    end=h[-1]['t']+HOUR
    # Require two actual OI measurements from INSIDE last completed candle.
    # Prevent use of current post-close OI for an earlier hourly entry.
    relevant=[x for x in rows if h[-1]['t']<=x['observed_ms']<end]
    if len(relevant)<2:return [],checks
    a,b=relevant[0],relevant[-1]
    if b['observed_ms']-a['observed_ms']<10*60*1000:return [],checks
    change=b['open_interest_base']/a['open_interest_base']-1
    candle=h[-1];volume=sum(x['v'] for x in h[-21:-1])/20
    if volume<=0:return [],checks
    expansion=candle['v']/volume>=1.4
    change_price=candle['c']/candle['o']-1
    setups=[]
    checks={model:'CHECKED_NO_SIGNAL' for model in MODELS}
    bullish=change>=.01 and change_price>=.005 and expansion
    bearish=change>=.01 and change_price<=-.005 and expansion
    # Squeeze proxy: price rises as OI shrinks; NOT proof of short liquidation.
    squeeze=change<=-.01 and change_price>=.008 and expansion
    for model,side,passed in (
         (MODELS[0],'LONG',bullish),(MODELS[1],'SHORT',bearish),
         (MODELS[2],'LONG',squeeze)):
        if not passed:continue
        z=make(model,symbol,'1h',h,side,1.5,1.5)
        if z:
            z['oi_change_pct_observed']=round(change*100,3)
            setups.append(z);checks[model]='CANDIDATE'
    return setups,checks
