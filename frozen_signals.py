"""Frozen KASKAD SHORT 1H and REVERSAL LONG 4H signal gates.

Reconstructed from Phase2 phase2/kaskad.py, phase2/quant.py and
Phase3 phase3/strategies.py, Paper_Plan_RU.md. Read-only PAPER.
Uses only closed OHLCV. Never sends exchange orders.
"""
import json
from pathlib import Path
from datetime import datetime, timezone, timedelta

ALT_UNIVERSE = ('SOL', 'TRX', 'DOGE', 'XRP', 'ADA', 'AVAX',
                'LINK', 'DOT', 'AAVE', 'ARB', 'OP', 'SEI',
                'SUI', 'INJ', 'NEAR', 'RUNE')
HOUR_MS = 3_600_000
FOUR_MS = 4 * HOUR_MS


def ema(vals, n):
    a = 2 / (n + 1)
    out = []
    value = vals[0]
    for i, x in enumerate(vals):
        value = value * (1 - a) + x * a
        out.append(value if i >= n - 1 else None)
    return out


def atr(bars, n=14):
    tr = []
    for i, b in enumerate(bars):
        prior = bars[i-1]['c'] if i else b['c']
        tr.append(max(b['h']-b['l'], abs(b['h']-prior), abs(b['l']-prior)))
    # Archived quant.features uses ewm(alpha=1/14, adjust=False, min_periods=14)
    out = []
    value = tr[0]
    for i, x in enumerate(tr):
        if i:
            value = ((n-1)*value + x)/n
        out.append(value if i >= n-1 else None)
    return out


def _recent_ema(bars):
    return ema([b['c'] for b in bars], 50), ema([b['c'] for b in bars], 200)


def reversal_at(rows, btc_rows, i):
    """Frozen Phase3: Binance_proxy 4h, 10d previous EMA bear, bull BTC."""
    if i < 260:
        return None
    bi = next((j for j in range(len(btc_rows)-1,-1,-1)
               if btc_rows[j]['t']==rows[i]['t']),-1)
    if bi < 200:
        return None
    c50, c200 = _recent_ema(rows)
    b50, b200 = _recent_ema(btc_rows)
    if any(x is None for x in (c50[i],c200[i],b50[bi],b200[bi],c50[i-3])):
        return None
    prior_down = any(c50[j] is not None and c200[j] is not None
                     and c50[j] < c200[j] for j in range(i-60, i))
    bar = rows[i]
    prior6high = max(b['h'] for b in rows[i-6:i])
    priorvol = sum(b['v'] for b in rows[i-20:i])/20
    bull_btc = btc_rows[bi]['c'] > b50[bi] > b200[bi]
    if not (prior_down and bull_btc and bar['c']>c50[i]
            and c50[i]>c50[i-3] and bar['c']>prior6high
            and priorvol>0 and bar['v']>=1.5*priorvol):
        return None
    a=atr(rows)[i]
    if a is None or a<=0: return None
    # Model stop uses NEXT 4h open minus 2 ATR. Here display
    # only an indicative reference based on closed signal candle.
    stop=bar['c']-2*a
    if stop<=0: return None
    return {'stop':stop, 'take':bar['c']+2*(bar['c']-stop),
            'atr':a,'source':'BingX','bar_open_ms':bar['t'],
            'bar_close_ms':bar['t']+FOUR_MS,'rule':'REVERSAL_LONG_4H'}


def reversal_long_4h(rows, btc_rows):
    """Latest 4h candidate with 6-bar per-symbol cooldown."""
    if len(rows)<270 or len(btc_rows)<270: return None
    if rows[-1]['t']!=btc_rows[-1]['t']: return None  # same 4h closing clock
    # Phase3 cooldown 6 * 4h, no historical look-ahead.
    last=-10**18
    hit=None
    for i in range(260,len(rows)):
        x=reversal_at(rows,btc_rows,i)
        if x is not None and x['bar_close_ms']-last >= 6*FOUR_MS:
            last=x['bar_close_ms']
            if i==len(rows)-1: hit=x
    return hit


def pivot_bear(bars, j):
    """Exactly the two-right-hand-bar fractal confirmation from quant.py."""
    highs=[];lows=[];last_hi=-999;last_lo=-999
    for i in range(j+1):
        if i < 4: continue
        middle=bars[i-2]
        if middle['h']==max(z['h'] for z in bars[i-4:i+1]):
            hv=middle['h']
            if not highs or hv!=highs[-1] or i-last_hi>1:
                highs.append(hv)
            last_hi=i
        if middle['l']==min(z['l'] for z in bars[i-4:i+1]):
            lv=middle['l']
            if not lows or lv!=lows[-1] or i-last_lo>1:
                lows.append(lv)
            last_lo=i
    return len(highs)>1 and len(lows)>1 and highs[-1]<highs[-2] and lows[-1]<lows[-2]


def market_early4h(rows, T):
    """BTC and ETH each must close under falling EMA50 with lower pivots."""
    if not rows: return False
    i=next((j for j in range(len(rows)-1,-1,-1)
            if rows[j]['t']+FOUR_MS<=T),-1)
    if i < 205 or T-(rows[i]['t']+FOUR_MS)>FOUR_MS:
        return False
    c50,_ =_recent_ema(rows)
    return (c50[i] is not None and c50[i-3] is not None
            and rows[i]['c']<c50[i] and c50[i]<c50[i-3]
            and pivot_bear(rows,i))


def _now_utc_ms():
    return int(datetime.now(timezone.utc).timestamp()*1000)


def cmc_eligible(sym, T, rank_snapshot):
    """Original Phase2 rank <= 200; known 2d after date; expires in 10d."""
    ts=rank_snapshot.get('known_after_ms')
    if not isinstance(ts,int) or T<ts or T-ts>10*86400000:
        return False
    return 0<int(rank_snapshot.get('ranks',{}).get(sym,999999))<=200


def _at_time(rows, T, step):
    # Last completed exactly T; no lookahead and no recycled stale candle.
    for i in range(len(rows)-1,-1,-1):
        if rows[i]['t']+step == T:
            return i
        if rows[i]['t']+step < T:
            return None
    return None


def kaskad_short_1h(market, rank_snapshot):
    """Freeze: BingX 1h, BTC impulse, early market4h, one weakest alt, 1.5R."""
    btc=market.get(('BTC','1h'));b4=market.get(('BTC','4h'))
    e4=market.get(('ETH','4h'))
    if not btc or not b4 or not e4 or len(btc)<220:
        return None
    now=btc[-1]['t']+HOUR_MS
    if not cmc_eligible('SOL',now,rank_snapshot):
        # A stale or absent CMC snapshot invalidates *all* candidate rank checks.
        return None
    clos=[b['c'] for b in btc]
    ats=atr(btc)
    raw_impulses=[]
    last=-10**18
    for i in range(205,len(btc)):
        a=ats[i]
        if a is None:continue
        r=btc[i]
        vol=sum(b['v'] for b in btc[i-20:i])/20
        cond=(r['o']-r['c']>=a and r['c']<min(z['l'] for z in btc[i-3:i])
              and vol>0 and r['v']>=1.2*vol)
        if not cond:continue
        T=r['t']+HOUR_MS
        if T-last<FOUR_MS:continue
        last=T
        if (market_early4h(b4,T) and market_early4h(e4,T)):
            raw_impulses.append(T)
    # Search possible impulsive BTC onsets covering the latest bar only.
    for onset in reversed(raw_impulses):
        if onset>now or now-onset>FOUR_MS:continue
        for T in range(onset,now+1,HOUR_MS):
            if not (market_early4h(b4,T) and market_early4h(e4,T)):
                continue
            k=_at_time(btc,T,HOUR_MS)
            if k is None or k<24: continue
            br4=btc[k]['c']/btc[k-4]['c']-1
            br24=btc[k]['c']/btc[k-24]['c']-1
            weak=[]
            for sym in ALT_UNIVERSE:
                if not cmc_eligible(sym,T,rank_snapshot):continue
                ar=market.get((sym,'1h'))
                if not ar:continue
                ai=_at_time(ar,T,HOUR_MS)
                if ai is None or ai<205:continue
                close=ar[ai]['c'];a4=close/ar[ai-4]['c']-1
                a24=close/ar[ai-24]['c']-1
                if not (a4<br4 and a24<br24):continue
                vavg=sum(x['v'] for x in ar[ai-20:ai])/20
                if vavg<=0 or ar[ai]['v']<1.5*vavg:continue
                c50,_=_recent_ema(ar[:ai+1])
                if c50[-1] is None:continue
                prior6high=max(x['h'] for x in ar[ai-6:ai])
                prior3low=min(x['l'] for x in ar[ai-3:ai])
                if not (prior6high>=0.995*c50[-1] and close<c50[-1]
                        and close<prior3low):continue
                aa=atr(ar[:ai+1])[-1]
                if aa is None:continue
                stop=max(ar[ai]['h'],prior6high)+.1*aa
                if stop<=close:continue
                weak.append((a4-br4+a24-br24,sym,close,stop,T,aa))
            if weak:
                # Only the earliest qualifying close within this onset's window.
                if T!=now:return None
                weak.sort(key=lambda w:(w[0],w[1]))
                _,sym,entry_ref,stop,T,aa=weak[0]
                return {'symbol':sym,'stop':stop,
                        'take':entry_ref-1.5*(stop-entry_ref),
                        'signal_close_reference':entry_ref,'atr':aa,
                        'rule':'KASKAD_SHORT_1H',
                        'bar_open_ms':T-HOUR_MS,'bar_close_ms':T,
                        'source':'BingX',
                        'cmc_snapshot':rank_snapshot.get('snapshot_date')}
    return None
