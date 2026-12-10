"""Prospective daily BingX paper replay. Each arm has two independent slots."""
import json
from pathlib import Path
from statistics import mean

DAY = 86400000
SYMBOLS = ('BTC', 'ETH', 'SOL')
RULES = {'swing10': (10, 7, 1.5), 'position55': (55, 40, 2.5)}
API = 'https://open-api.bingx.com/openApi/swap/'


def evaluate(rows, day, length, filtered):
    history = [rows[day-i*DAY] for i in range(1, max(length+1, 55)+1)]
    close = history[0]['close']
    channel = history[1:length+1]
    side = int(close > max(b['high'] for b in channel)) - int(close < min(b['low'] for b in channel))
    if filtered:
        slope = mean(b['close'] for b in history[:50])-mean(b['close'] for b in history[5:55])
        if side*slope <= 0:
            side = 0
    atr = mean(max(b['high']-b['low'], abs(b['high']-prev['close']), abs(b['low']-prev['close']))
               for b,prev in zip(history[:14],history[1:15]))
    return side, atr


def step(arm, market, rates, day, rule, filtered):
    length, hold, mult = RULES[rule]
    positions = arm['open']
    for symbol in SYMBOLS:
        if symbol in positions or len(positions)>=2:
            continue
        side, atr = evaluate(market[symbol], day, length, filtered)
        if side and atr>0:
            entry = market[symbol][day]['open']*(1+side*.0005)
            positions[symbol] = dict(start=day,side=side,entry=entry,risk=mult*atr,funding=0.)
    for symbol,pos in list(positions.items()):
        bar = market[symbol][day]
        side,entry,risk = (pos[k] for k in ('side','entry','risk'))
        stop,take = entry-side*risk,entry+side*2*risk
        exit_price = None
        if (bar['low']<=stop if side==1 else bar['high']>=stop):
            exit_price = min(stop,bar['open']) if side==1 else max(stop,bar['open'])
            reason = 'stop'
        elif (bar['high']>=take if side==1 else bar['low']<=take):
            exit_price,reason = take,'take'
        elif day-pos['start'] >= (hold-1)*DAY:
            exit_price,reason = bar['close'],'timeout'
        for stamp,payment in rates[symbol]:
            if day<=stamp<day+DAY and stamp>pos['start']:
                cash = -side*payment
                uncertain = exit_price is not None and reason!='timeout' and stamp>day
                pos['funding'] += min(0,cash) if uncertain else cash
        if exit_price is not None:
            fill = exit_price*(1-side*.0005)
            net = (side*(fill-entry)-.0005*(entry+fill)+pos['funding'])/risk
            arm['closed'].append(dict(pos,symbol=symbol,end=day,reason=reason,net_r=net))
            del positions[symbol]


def update(root, get, now):
    path = Path(root)/'daily_breakout_paper.json'
    today = now//DAY*DAY
    if path.exists():
        doc = json.loads(path.read_text(encoding='utf-8'))
    else:
        doc = dict(first_day=today+DAY,next_day=today+DAY,arms={
            rule+suffix:dict(open={},closed=[]) for rule in RULES for suffix in ('','_slope')})
    if doc['next_day']<today:
        market,rates = {},{}
        def fetch(route,params):
            result=get(API+route,params)
            if str(result.get('code'))!='0' or not result.get('data'):
                raise ValueError('BingX daily data unavailable')
            return result['data']
        for symbol in SYMBOLS:
            params=dict(symbol=symbol+'-USDT')
            candles=fetch('v3/quote/klines',dict(params,interval='1d',limit=1000))
            market[symbol]={int(b['time']):{k:float(b[k]) for k in ('open','high','low','close')} for b in candles}
            rates[symbol]=[]
            cursor=doc['next_day']
            while cursor<today:
                end=min(cursor+7*DAY,today)
                payments=fetch('v2/quote/fundingRate',dict(params,startTime=cursor,endTime=end-1,limit=200))
                parsed={int(b['fundingTime']):float(b['fundingRate'])*float(b['markPrice']) for b in payments}
                times=sorted(t for t in parsed if cursor<=t<end)
                if not times or max(b-a for a,b in zip([cursor]+times,times+[end]))>8*3600000:
                    raise ValueError('Incomplete funding history')
                rates[symbol].extend((t,parsed[t]) for t in times)
                cursor=end
        while doc['next_day']<today:
            day=doc['next_day']
            for name,arm in doc['arms'].items():
                step(arm,market,rates,day,name.split('_')[0],name.endswith('_slope'))
            doc['next_day']+=DAY
    if not path.exists() or doc.get('saved_through')!=doc['next_day']:
        doc['saved_through']=doc['next_day']
        tmp=path.with_suffix('.tmp')
        tmp.write_text(json.dumps(doc,indent=2),encoding='utf-8')
        tmp.replace(path)
    return {name:dict(closed=len(a['closed']),open=len(a['open']),net_r=round(sum(t['net_r'] for t in a['closed']),4))
            for name,a in doc['arms'].items()}
