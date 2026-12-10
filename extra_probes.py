"""Prospective unvalidated native BingX PAPER hypotheses. Never execute orders."""
from math import sqrt
EXTRA_NAMES=('SWEEP_REVERSAL_LONG_1H','SWEEP_REVERSAL_SHORT_1H',
 'BREAK_RETEST_SHORT_1H','ROLLING_VWAP_REV_LONG_15M',
 'ROLLING_VWAP_REV_SHORT_15M','BB_SQUEEZE_LONG_1H',
 'BB_SQUEEZE_SHORT_1H','EMA_PULLBACK_LONG_1H',
 'EMA_PULLBACK_SHORT_1H','FAILED_BREAKDOWN_LONG_1H')
def mean(xs):return sum(xs)/len(xs)
def std(xs):
    m=mean(xs);return sqrt(mean([(x-m)**2 for x in xs]))
def ema(xs,n):
    a=2/(n+1);v=xs[0]
    for x in xs[1:]:v=(1-a)*v+a*x
    return v
def latest(symbol,market,make):
    out=[];status={name:'NATIVE_DATA_MISSING' for name in EXTRA_NAMES}
    def add(name,side,frame,rows,condition):
        status[name]='CHECKED_NO_SIGNAL'
        if condition:
            z=make(name,symbol,frame,rows,side)
            if z:out.append(z);status[name]='CANDIDATE'
    h=market.get((symbol,'1h'));f=market.get((symbol,'4h'));q=market.get((symbol,'15m'))
    if h and f and len(h)>=105 and len(f)>=55:
        b=h[-1];p=h[-2];prior=h[-21:-1];cs=[r['c'] for r in h]
        low=min(r['l'] for r in prior);high=max(r['h'] for r in prior)
        volume=mean([r['v'] for r in prior]);ratio=b['v']/volume if volume>0 else 0
        fs=[r['c'] for r in f];bull=f[-1]['c']>ema(fs,50);bear=not bull
        add('SWEEP_REVERSAL_LONG_1H','LONG','1h',h,b['l']<low and b['c']>low and b['c']>b['o'] and ratio>=1.2)
        add('SWEEP_REVERSAL_SHORT_1H','SHORT','1h',h,b['h']>high and b['c']<high and b['c']<b['o'] and ratio>=1.2)
        floor=min(r['l'] for r in h[-22:-2])
        add('BREAK_RETEST_SHORT_1H','SHORT','1h',h,bear and p['c']<floor and p['o']>=floor and b['h']>=floor and b['c']<floor and b['c']<b['o'] and ratio>=1)
        widths=[]
        for j in range(len(cs)-61,len(cs)-1):
            w=cs[j-19:j+1]
            if len(w)==20 and mean(w)>0:widths.append(4*std(w)/mean(w))
        c20=cs[-21:-1];m=mean(c20);d=std(c20)
        squeeze=bool(len(widths)>=40 and widths[-1]<=sorted(widths)[len(widths)//4])
        add('BB_SQUEEZE_LONG_1H','LONG','1h',h,squeeze and bull and b['c']>m+2*d and ratio>=1.2)
        add('BB_SQUEEZE_SHORT_1H','SHORT','1h',h,squeeze and bear and b['c']<m-2*d and ratio>=1.2)
        e20=ema(cs[-81:-1],20);e50=ema(cs[-101:-1],50)
        add('EMA_PULLBACK_LONG_1H','LONG','1h',h,bull and e20>e50 and b['l']<=e20 and b['c']>e20 and b['c']>b['o'] and ratio>=1)
        add('EMA_PULLBACK_SHORT_1H','SHORT','1h',h,bear and e20<e50 and b['h']>=e20 and b['c']<e20 and b['c']<b['o'] and ratio>=1)
        low12=min(r['l'] for r in h[-13:-1]);drop=b['c']/h[-73]['c']-1
        add('FAILED_BREAKDOWN_LONG_1H','LONG','1h',h,drop<=-.08 and b['l']<low12 and b['c']>low12 and b['c']>b['o'] and ratio>=1.3)
    if q and len(q)>=125:
        prev=q[-97:-1];b=q[-1];volume=sum(r['v'] for r in prev)
        if volume>0:
            vwap=sum(((r['h']+r['l']+r['c'])/3)*r['v'] for r in prev)/volume
            sd=std([r['c'] for r in prev]);last=q[-2]['c']
            v20=mean([r['v'] for r in q[-21:-1]]);ratio=b['v']/v20 if v20>0 else 0
            add('ROLLING_VWAP_REV_LONG_15M','LONG','15m',q,last<vwap-2*sd and b['c']>vwap-2*sd and b['c']>b['o'] and ratio>=1.1)
            add('ROLLING_VWAP_REV_SHORT_15M','SHORT','15m',q,last>vwap+2*sd and b['c']<vwap+2*sd and b['c']<b['o'] and ratio>=1.1)
    return out,status
