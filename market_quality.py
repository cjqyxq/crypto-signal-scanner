"""Native BingX public perpetual book monitoring; read-only.

Snapshot-only: bid/ask, spread, visible depth, and hypothetical sweep cost.
Cannot establish maker limit fill probability, hidden depth, queue priority
or actual realized slippage. Public /openApi/swap/v2/quote/depth, no keys.
"""
from datetime import datetime,timezone
import math

BOOK_URL='https://open-api.bingx.com/openApi/swap/v2/quote/depth'
MONITORED=('NEAR','OP','AAVE','BTC','ETH')
ORDER_USDT=100.0
NEAR_MAX_SPREAD_BPS=20.0
NEAR_MIN_DEPTH_USDT=250.0
HISTORY_DAYS=7
LIMIT_HISTORY=7*24*4+15


def parse_levels(levels, descending):
    if not isinstance(levels,list):raise ValueError('orderbook levels missing')
    out=[]
    for entry in levels:
        if not isinstance(entry,(tuple,list)) or len(entry)<2:raise ValueError('invalid depth row')
        p,q=float(entry[0]),float(entry[1])
        if not(math.isfinite(p) and math.isfinite(q) and p>0 and q>=0):
            raise ValueError('invalid price/qty')
        if q>0:out.append((p,q))
    out.sort(key=lambda a:a[0],reverse=descending)
    if not out:raise ValueError('empty book side')
    return out


def sweep_cost_bps(levels,side,notional_usdt,mid):
    """Market sweep for a hypothetical BUY/SELL of notional_usdt at midpoint.

    levels are [price, base_quantity], not notional. Return None if
    displayed 20-level orderbook cannot fill the hypothetical size.
    """
    qty_needed=notional_usdt/mid
    remain=qty_needed
    paid=0.0
    for price,qty in levels:
        executed=min(qty,remain)
        paid+=executed*price
        remain-=executed
        if remain<=1e-10:break
    if remain>1e-8:return None
    vwap=paid/qty_needed
    return round(10000*((vwap/mid-1) if side=='buy' else (1-vwap/mid)),3)


def summarize_depth(data,observed_ms,notional_usdt=ORDER_USDT):
    if not isinstance(data,dict):raise ValueError('no order book data')
    bids=parse_levels(data.get('bids'),True)
    asks=parse_levels(data.get('asks'),False)
    bid,ask=bids[0][0],asks[0][0]
    if bid>=ask:raise ValueError('crossed_or_locked_orderbook')
    mid=(bid+ask)/2.0
    spread_bps=10000*(ask-bid)/mid
    if not math.isfinite(spread_bps) or spread_bps>3000:
        raise ValueError('unreasonable orderbook spread')
    def depth(side):
        return sum(p*q for p,q in side if abs(p/mid-1)<=.005)
    buy=sweep_cost_bps(asks,'buy',notional_usdt,mid)
    sell=sweep_cost_bps(bids,'sell',notional_usdt,mid)
    source_t=data.get('T',data.get('ts'))
    if source_t is not None:
        source_t=int(source_t)
        if source_t<1e11:source_t*=1000
        # Some API responses omit T, in which case reception time is all
        # we have; never pretend that is the matching order book event time.
        if source_t>observed_ms+60_000 or observed_ms-source_t>120_000:
            raise ValueError('stale_orderbook')
    return {'observed_ms':observed_ms,
            'observed_utc':datetime.fromtimestamp(observed_ms/1000,timezone.utc).isoformat(),
            'exchange_book_timestamp_ms':source_t,
            'best_bid':bid,'best_ask':ask,
            'spread_bps':round(spread_bps,3),
            'top_bid_usdt':round(bid*bids[0][1],2),
            'top_ask_usdt':round(ask*asks[0][1],2),
            'bid_depth_within_0_5pct_usdt':round(depth(bids),2),
            'ask_depth_within_0_5pct_usdt':round(depth(asks),2),
            'hypothetical_usdt':notional_usdt,
            'buy_sweep_cost_bps':buy,'sell_sweep_cost_bps':sell,
            'sampling':'snapshot_only_not_a_maker_fill_probability'}


def sample(symbol,http_json,now_ms):
    try:
        doc=http_json(BOOK_URL,{'symbol':f'{symbol}-USDT','limit':20})
        if str(doc.get('code',0)) not in ('0','00000'):
            raise ValueError('BingX depth code='+str(doc.get('code')))
        # Timestamp from API when included, otherwise mark only as
        # reception time, not as exchange event time.
        out=summarize_depth(doc.get('data'),now_ms)
        out['symbol']=symbol
        out['source']='BingX'
        out['status']='OK'
        return out
    except Exception as exc:
        return {'symbol':symbol,'source':'BingX','observed_ms':now_ms,
                'status':'UNVERIFIED','error':str(exc)[:150]}


def near_quality_gate(book):
    if not book or book.get('status')!='OK':return 'UNVERIFIED'
    if book['spread_bps']>NEAR_MAX_SPREAD_BPS:return 'SPREAD_TOO_WIDE'
    if min(book['bid_depth_within_0_5pct_usdt'],
           book['ask_depth_within_0_5pct_usdt'])<NEAR_MIN_DEPTH_USDT:
        return 'DEPTH_TOO_THIN'
    if book['buy_sweep_cost_bps'] is None or book['sell_sweep_cost_bps'] is None:
        return 'DEPTH_CANNOT_FILL_100_USDT'
    return 'SNAPSHOT_PASS_NOT_FILL_PROOF'


def update_history(history,books,now_ms):
    rows=history.get('snapshots',[])
    if not isinstance(rows,list):rows=[]
    minimum=now_ms-HISTORY_DAYS*86400000
    existing={(r['symbol'],r['observed_ms']) for r in rows
              if isinstance(r,dict) and 'symbol' in r and 'observed_ms' in r}
    for b in books.values():
        key=(b['symbol'],b['observed_ms'])
        if key not in existing:rows.append(b)
    history['snapshots']=sorted(
        (r for r in rows if r.get('observed_ms',0)>=minimum),
        key=lambda x:x['observed_ms'])[-LIMIT_HISTORY*len(MONITORED):]
    history['format']='BingX public depth snapshots; not full depth feed'
    history['history_days']=HISTORY_DAYS
    return history


def summary(history):
    rows=history.get('snapshots',[])
    result={}
    for symbol in MONITORED:
        rs=[r for r in rows if r.get('symbol')==symbol]
        ok=[r for r in rs if r.get('status')=='OK']
        vals=sorted(r['spread_bps'] for r in ok)
        if vals:
            p50=vals[len(vals)//2]
            p90=vals[min(len(vals)-1,int(.9*len(vals)))]
        else:p50=p90=None
        result[symbol]={'samples':len(rs),'valid_samples':len(ok),
                        'spread_median_bps':p50,'spread_p90_bps':p90,
                        'latest_status':rs[-1]['status'] if rs else 'MISSING'}
    return result
