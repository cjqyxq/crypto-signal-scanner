"""Frozen research backtest: indicator strategies on native BingX 4H OHLCV.

No keys, orders or optimization. A single completed 4H candle generates
a signal; fills are hypothetical at next candle OPEN, with SL-first intrabar.
Shared fixed parameters; independently separate train/valid/OOS periods.
Prior OOS research makes this a *reused historical audit*, not unseen proof.

Fetch a full 2024-11-15..2026-11-15 native history for each supported coin.
If pagination creates gaps / partial listing, EXCLUDE the symbol; NEVER
pretend a partial history is 2 years.
"""
import json, math, os, statistics, time, urllib.parse, urllib.request
from datetime import datetime,timezone
from pathlib import Path
from collections import defaultdict

START=datetime(2024,11,15,tzinfo=timezone.utc)
VALID=datetime(2025,11,15,tzinfo=timezone.utc)
OOS=datetime(2026,5,15,tzinfo=timezone.utc)
END=datetime(2026,11,15,tzinfo=timezone.utc)
STEP=4*3600000
SYMBOLS=('BTC','ETH','SOL','XRP','ADA','DOGE','LINK','AVAX','NEAR','SUI',
         'AAVE','ARB','OP','INJ','RUNE','DOT')
API='https://open-api.bingx.com/openApi/swap/v3/quote/klines'
FEE=.0005
SLIPS=(.0005,.002,.005)
MAX_BARS=12
RR=2.
ATR_MULT=1.5
MIN_PER_SPLIT=15
RULES=(
 'EMA20_50_CROSS_LONG','EMA20_50_CROSS_SHORT',
 'RSI14_REBOUND_LONG','RSI14_REJECT_SHORT',
 'MACD_CROSS_LONG','MACD_CROSS_SHORT',
 'BB20_REENTRY_LONG','BB20_REENTRY_SHORT',
 'MACD_ADX25_LONG','MACD_ADX25_SHORT',
 'EMA_PULLBACK_VOL_LONG','EMA_PULLBACK_VOL_SHORT',
)

def stamp(d):return int(d.timestamp()*1000)
def get_json(url,params):
    path=url+'?'+urllib.parse.urlencode(params)
    err=None
    for attempt in range(3):
        try:
            req=urllib.request.Request(path,headers={'User-Agent':'Signal2-IndicatorResearch/1.0'})
            with urllib.request.urlopen(req,timeout=20) as response:
                result=json.load(response)
            if str(result.get('code',0)) not in ('0','00000'):
                raise ValueError('BingX code '+str(result.get('code'))+':'+str(result.get('msg'))[:60])
            data=result.get('data')
            if not isinstance(data,list):
                raise ValueError('BingX returned non-list klines')
            return data
        except Exception as exc:
            err=exc
            time.sleep((attempt+1)*1.5)
    raise RuntimeError('BingX history unavailable: '+str(err)[:140])

def row_from_exchange(row):
    if not isinstance(row,dict):
        raise ValueError('BingX kline expected object')
    t=int(row.get('time',row.get('openTime',0)))
    t=t*1000 if t<10**11 else t
    r={'t':t,'o':float(row['open']),'h':float(row['high']),
       'l':float(row['low']),'c':float(row['close']),
       'v':float(row['volume'])}
    if (r['c']<=0 or r['o']<=0 or r['l']<=0 or r['v']<0 or
        not all(math.isfinite(x) for x in r.values()) or
        r['h']<max(r['c'],r['o'],r['l'])):
        raise ValueError('invalid BingX candle')
    return r

def download(symbol,start=START,end=END):
    a,b=stamp(start),stamp(end)
    batches=0
    rows={}
    for begin in range(a,b,950*STEP):
        window_end=min(b,begin+950*STEP)
        candles=get_json(API,{'symbol':symbol+'-USDT','interval':'4h',
                              # BingX startTime can act exclusive; -1ms includes boundary.
                              'startTime':begin-1,'endTime':window_end,
                              'limit':1000})
        for raw in candles:
            r=row_from_exchange(raw)
            if begin<=r['t']<window_end:
                rows[r['t']]=r
        batches+=1
        time.sleep(.35)
    result=[rows[t] for t in sorted(rows)]
    expected=(b-a)//STEP
    gap=sum(result[i]['t']-result[i-1]['t']!=STEP
            for i in range(1,len(result)))
    covered=(len(result)==expected and result and
             result[0]['t']==a and result[-1]['t']==b-STEP and not gap)
    audit={'symbol':symbol,'rows':len(result),'expected':expected,
           'full_coverage':bool(covered),'missing_count':max(0,expected-len(result)),
           'noncontiguous_gaps':gap,'first_ms':result[0]['t'] if result else None,
           'last_ms':result[-1]['t'] if result else None,'pages':batches}
    return result,audit

def ema(values,period):
    ans=[];v=None;k=2/(period+1)
    for x in values:
        v=x if v is None else k*x+(1-k)*v
        ans.append(v)
    return ans

def rsi(values,period=14):
    n=len(values);out=[None]*n
    if n<=period:return out
    gains=[max(0,values[i]-values[i-1]) for i in range(1,n)]
    losses=[max(0,values[i-1]-values[i]) for i in range(1,n)]
    up=sum(gains[:period])/period
    dn=sum(losses[:period])/period
    out[period]=100 if dn==0 else 100-100/(1+up/dn)
    for i in range(period+1,n):
        up=(up*(period-1)+gains[i-1])/period
        dn=(dn*(period-1)+losses[i-1])/period
        out[i]=100 if dn==0 else 100-100/(1+up/dn)
    return out

def atr_adx(rows,period=14):
    n=len(rows);atr=[None]*n;adx=[None]*n
    tr=[0.]*n;plus=[0.]*n;minus=[0.]*n
    for i in range(1,n):
        cur,prev=rows[i],rows[i-1]
        tr[i]=max(cur['h']-cur['l'],abs(cur['h']-prev['c']),abs(cur['l']-prev['c']))
        up=cur['h']-prev['h'];dn=prev['l']-cur['l']
        plus[i]=up if up>dn and up>0 else 0
        minus[i]=dn if dn>up and dn>0 else 0
    if n<=2*period:return atr,adx
    tr_s=sum(tr[1:period+1]);p_s=sum(plus[1:period+1]);m_s=sum(minus[1:period+1])
    dx=[]
    for i in range(period,n):
        if i>period:
            tr_s=tr_s-tr_s/period+tr[i]
            p_s=p_s-p_s/period+plus[i]
            m_s=m_s-m_s/period+minus[i]
        atr[i]=tr_s/period
        denom=p_s+m_s
        dx_i=(100*abs(p_s-m_s)/denom if denom else 0)
        dx.append(dx_i)
        if len(dx)==period: adx[i]=sum(dx)/period
        elif len(dx)>period: adx[i]=(adx[i-1]*(period-1)+dx_i)/period
    return atr,adx

def indicators(rows):
    close=[x['c'] for x in rows]
    e12=ema(close,12);e26=ema(close,26)
    macd=[x-y for x,y in zip(e12,e26)]
    signal=ema(macd,9)
    atr,adx=atr_adx(rows)
    return {'ema20':ema(close,20),'ema50':ema(close,50),
            'ema200':ema(close,200),'rsi':rsi(close),
            'macd':macd,'macd_signal':signal,'atr':atr,'adx':adx}

def signals(rows,ind,i):
    """Evaluate ONLY data up to CLOSED row i. Pure, fixed thresholds."""
    if i<220:return []
    r=rows[i];p=rows[i-1]
    v20=sum(x['v'] for x in rows[i-20:i])/20
    volume=bool(v20>0 and r['v']/v20>=1.2)
    e20,e50=ind['ema20'],ind['ema50']
    m,sg=ind['macd'],ind['macd_signal']
    rs=ind['rsi'];ad=ind['adx']
    c20=[x['c'] for x in rows[i-19:i+1]]
    prev20=[x['c'] for x in rows[i-20:i]]
    mu=statistics.mean(c20);sd=statistics.pstdev(c20)
    prev_mu=statistics.mean(prev20);prev_sd=statistics.pstdev(prev20)
    bits={
        'EMA20_50_CROSS_LONG':e20[i-1]<=e50[i-1] and e20[i]>e50[i],
        'EMA20_50_CROSS_SHORT':e20[i-1]>=e50[i-1] and e20[i]<e50[i],
        'RSI14_REBOUND_LONG':rs[i-1] is not None and rs[i-1]<=30<rs[i],
        'RSI14_REJECT_SHORT':rs[i-1] is not None and rs[i-1]>=70>rs[i],
        'MACD_CROSS_LONG':m[i-1]<=sg[i-1] and m[i]>sg[i],
        'MACD_CROSS_SHORT':m[i-1]>=sg[i-1] and m[i]<sg[i],
        'BB20_REENTRY_LONG':p['c']<prev_mu-2*prev_sd and r['c']>=mu-2*sd,
        'BB20_REENTRY_SHORT':p['c']>prev_mu+2*prev_sd and r['c']<=mu+2*sd,
        'MACD_ADX25_LONG':m[i-1]<=sg[i-1] and m[i]>sg[i] and
                          ad[i] is not None and ad[i]>=25 and
                          r['c']>ind['ema200'][i],
        'MACD_ADX25_SHORT':m[i-1]>=sg[i-1] and m[i]<sg[i] and
                           ad[i] is not None and ad[i]>=25 and
                           r['c']<ind['ema200'][i],
        'EMA_PULLBACK_VOL_LONG':r['c']>e50[i] and e20[i]>e50[i] and
                                r['l']<=e20[i] and r['c']>r['o'] and volume,
        'EMA_PULLBACK_VOL_SHORT':r['c']<e50[i] and e20[i]<e50[i] and
                                 r['h']>=e20[i] and r['c']<r['o'] and volume
    }
    return [k for k,v in bits.items() if v]

def simulate(rows,index,side,stop,take):
    """Next OPEN; stop wins ambiguous candles. No intra-bar false precision."""
    start=index+1
    if start>=len(rows):return None
    entry=rows[start]['o']
    if not (stop<entry<take) if side==1 else not (take<entry<stop):
        return None
    last=min(len(rows)-1,index+MAX_BARS)
    for j in range(start,last+1):
        bar=rows[j]
        sl=(bar['l']<=stop) if side==1 else (bar['h']>=stop)
        tp=(bar['h']>=take) if side==1 else (bar['l']<=take)
        if sl:
            out=min(bar['o'],stop) if side==1 else max(bar['o'],stop)
            return {'entry':entry,'exit':out,'exit_idx':j,
                    'reason':'STOP_FIRST' if tp else 'STOP'}
        if tp:
            return {'entry':entry,'exit':take,'exit_idx':j,'reason':'TAKE'}
    return {'entry':entry,'exit':rows[last]['c'],'exit_idx':last,'reason':'TIMEOUT'}

def net_r(trade,slip):
    side=trade['side'];entry=trade['entry'];exit=trade['exit']
    ent=entry*(1+side*slip);out=exit*(1-side*slip)
    pnl=side*(out-ent)-FEE*(out+ent)
    distance=abs(entry-trade['stop'])
    return pnl/distance if distance>0 else None

def period(t):
    if t<stamp(VALID):return 'TRAIN'
    if t<stamp(OOS):return 'VALID'
    return 'OOS'

def backtest(symbol,rows):
    ind=indicators(rows)
    last_exit={k:-1 for k in RULES}
    trades=[]
    for i in range(220,len(rows)-MAX_BARS):
        a=ind['atr'][i]
        if not a or a<=0:continue
        names=signals(rows,ind,i)
        for name in names:
            if i<=last_exit[name]:continue
            side=-1 if name.endswith('SHORT') else 1
            close=rows[i]['c']
            stop=close-side*ATR_MULT*a
            take=close+side*ATR_MULT*a*RR
            if stop<=0 or take<=0 or not math.isfinite(stop+take):continue
            position=simulate(rows,i,side,stop,take)
            if position is None:continue
            trade={'symbol':symbol,'rule':name,'signal_ms':rows[i]['t']+STEP,
                   'side':side,'stop':stop,'take':take,**position}
            trade['period']=period(trade['signal_ms'])
            trade['risk_pct']=abs(close-stop)/close
            trade['r_05bps_slip']=round(net_r(trade,SLIPS[0]),6)
            trade['r_20bps_slip']=round(net_r(trade,SLIPS[1]),6)
            trade['r_50bps_slip']=round(net_r(trade,SLIPS[2]),6)
            trades.append(trade)
            last_exit[name]=position['exit_idx']
    return trades

def metrics(trades,key='r_20bps_slip'):
    rs=[t[key] for t in trades]
    n=len(rs)
    plus=sum(x for x in rs if x>0)
    minus=-sum(x for x in rs if x<0)
    total=sum(rs)
    out={'n':n,'net_r':round(total,3),
         'mean_r':round(total/n,4) if n else None,
         'win_pct':round(100*sum(x>0 for x in rs)/n,1) if n else None,
         'pf':round(plus/minus,3) if minus else None,
         'pf_state':('NO_LOSSES_UNDEFINED' if n and not minus else None)}
    return out

def evaluate(trades,coverage):
    rules={}
    for name in RULES:
        rs=[t for t in trades if t['rule']==name]
        splits={p:[t for t in rs if t['period']==p] for p in ('TRAIN','VALID','OOS')}
        report={'all':metrics(rs),'periods':{p:metrics(t) for p,t in splits.items()},
                'stress':{}}
        report['base_5bps']=metrics(rs,'r_05bps_slip')
        report['stress_50bps']=metrics(rs,'r_50bps_slip')
        sufficient=all(len(splits[p])>=MIN_PER_SPLIT for p in ('TRAIN','VALID','OOS'))
        positive=sufficient and all(metrics(splits[p])['net_r']>0 for p in ('TRAIN','VALID','OOS'))
        stress_ok=metrics(rs,'r_50bps_slip')['net_r']>0
        report['gate']=('HISTORICAL_REVIEW_ONLY_NEVER_AUTO_LIVE' if positive and stress_ok
                        else 'FAILED_OR_INSUFFICIENT_SPLIT_STRESS')
        report['full_history_symbols']=sorted({t['symbol'] for t in rs})
        rules[name]=report
    return {'status':'HISTORICAL_RESEARCH_NOT_LIVE_VALIDATION',
            'source':'BingX native swap v3 quote klines ONLY','timeframe':'4h',
            'start_utc':START.isoformat(),'end_exclusive_utc':END.isoformat(),
            'train_end_utc':VALID.isoformat(),'valid_end_utc':OOS.isoformat(),
            'exchange_coverage':coverage,'full_symbols':sum(r['full_coverage'] for r in coverage),
            'raw_model_trades':len(trades),'models_tested':len(RULES),
            'costs':{'taker_fee_bps_per_side':5,'slippage_scenarios_bps_per_side':[5,20,50],
                     'funding_modeled':False,'historical_spread_book_modeled':False},
            'execution':'Next 4H candle OPEN hypothetical, SL-first, stop 1.5x ATR14, target 2R, 12-bar timeout',
            'caveats':['History already used in prior project research; OOS not pristine',
                       'Cross-coin overlapping trades are not a single portfolio',
                       'Full listing/delisting history and latency unavailable'],
            'rules':rules,'live_allowed':False}

def main():
    coverage=[];all_trades=[]
    for symbol in SYMBOLS:
        try:
            rows,audit=download(symbol)
            if audit['full_coverage']:
                tx=backtest(symbol,rows);all_trades+=tx
                audit['trades']=len(tx)
            coverage.append(audit)
        except Exception as exc:
            coverage.append({'symbol':symbol,'full_coverage':False,
                             'error':type(exc).__name__+':'+str(exc)[:160]})
        print(symbol,coverage[-1],flush=True)
    result=evaluate(all_trades,coverage)
    dest=Path('indicator_backtest_results.json')
    dest.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    md=['# BingX native 4H indicators — historical two-year audit',
        'Source: BingX /openApi/swap/v3/quote/klines; 2024-11-15 to 2026-11-15 UTC.',
        'Fixed 12 rules; closed-bar signals; next-open hypothetical; FEE 5bp/side.',
        'SL = 1.5 ATR14, take = 2R, maximum 12 4H bars; SL-first ambiguous.',
        'Validation: TRAIN 2024-11-15—2025-11-14, VALID until 2026-05-14, OOS 2026-05-15—2026-11-14.',
        'No leverage or portfolio aggregation. 5/20/50bps slip PER SIDE. No funding/books.',
        'Not pristine OOS: this period has been used earlier in this project.',
        f"Coverage: {result['full_symbols']} fully verified instruments of {len(SYMBOLS)}, {len(all_trades)} model trades.",
        '', '| Model | N | Net R (20bp/side) | PF20 | TRAIN R | VALID R | OOS R | Net R 50bp/side | Gate |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---|']
    for name,obj in sorted(result['rules'].items(),
                           key=lambda kv:kv[1]['all']['net_r'],reverse=True):
        ss=obj['periods']
        md.append('| '+ ' | '.join([name,str(obj['all']['n']),str(obj['all']['net_r']),
            str(obj['all']['pf']),str(ss['TRAIN']['net_r']),str(ss['VALID']['net_r']),
            str(ss['OOS']['net_r']),str(obj['stress_50bps']['net_r']),obj['gate']])+' |')
    md+=['','**No model authorized for live trading.**',
         'All R sums are MODEL trade outcomes, not returns of one funded account.',
         'Partial-series contracts are excluded, not treated as 2-year tests.',
         'See indicator_backtest_results.json for symbol coverage and full rule metrics.']
    Path('INDICATOR_BACKTEST_4H_2Y.md').write_text('\n'.join(md)+'\n',encoding='utf-8')
    print('SUMMARY',json.dumps({'full':result['full_symbols'],
          'trades':len(all_trades),'rules':{k:{'n':v['all']['n'],
          'r':v['all']['net_r'],'oos':v['periods']['OOS']['net_r'],
          'gate':v['gate']} for k,v in result['rules'].items()}}),flush=True)

if __name__=='__main__':main()
