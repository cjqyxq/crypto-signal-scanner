"""Research-only 1H candidate alerts for named crash strategies.

These are single-bar closed-OHLCV reproductions of the 2026-11-16
archived BingX crash study. NO account access, NO trading, NO sizing.
Historical selections had been screened across many hypotheses, so
their return is not an independent expected-return estimate.
"""

RULES={
    'OP': {'threshold':0.10,'hours':72,'side':'SHORT',
           'family':'crash_continuation_short',
           'strategy':'OP_CRASH10_72H_SHORT_PAPER'},
    'AAVE': {'threshold':0.05,'hours':72,'side':'LONG',
             'family':'crash_reversal_long',
             'strategy':'AAVE_CRASH5_72H_LONG_PAPER'},
}
HOUR=3_600_000

def atr14_wilder(rows):
    tr=[]
    for i,b in enumerate(rows):
        p=rows[i-1]['c'] if i else b['c']
        tr.append(max(b['h']-b['l'],abs(b['h']-p),abs(b['l']-p)))
    vals=[];a=tr[0]
    for i,x in enumerate(tr):
        if i:a=(a*13+x)/14
        vals.append(a if i>=13 else None)
    return vals

def _qualifies_at(rows, i, rule):
    if i<210 or i<=rule['hours']+1:return False
    th=rule['threshold'];k=rule['hours']
    prev=rows[i-1]['c']/rows[i-k-1]['c']-1
    curr=rows[i]['c']/rows[i-k]['c']-1
    # New threshold event within the most recent twelve *closed* hours.
    crossing=any((rows[j]['c']/rows[j-k]['c']-1<=-th and
                  rows[j-1]['c']/rows[j-k-1]['c']-1>-th)
                 for j in range(max(k+1,i-11),i+1))
    if not crossing:return False
    r=rows[i];v20=sum(x['v'] for x in rows[i-20:i])/20
    if v20<=0:return False
    if rule['side']=='SHORT':
        return (r['c']<min(z['l'] for z in rows[i-3:i]) and
                r['o']>r['c'] and r['v']>=1.5*v20)
    return (r['c']>max(z['h'] for z in rows[i-3:i]) and
            r['c']>r['o'] and r['v']>=1.2*v20)

def latest_candidate(symbol, rows):
    rule=RULES.get(symbol)
    if not rule or len(rows)<300:return None
    step=HOUR
    if any(rows[i]['t']-rows[i-1]['t']!=step
           for i in range(1,len(rows))):
        return None
    i=len(rows)-1
    if not _qualifies_at(rows,i,rule):return None
    # Conservative cooldown: a previous qualifying bar suppresses
    # duplicate alerts for this symbol for 24h (not an execution claim).
    if any(_qualifies_at(rows,j,rule) for j in range(i-24,i)):
        return None
    at=atr14_wilder(rows)[-1]
    if not at or at<=0:return None
    curr=rows[-1];close=curr['c']
    if rule['side']=='SHORT':
        stop=max(curr['h'],max(z['h'] for z in rows[-7:-1]))+.1*at
        risk=stop-close
        take=close-1.5*risk
    else:
        stop=min(curr['l'],min(z['l'] for z in rows[-7:-1]))-.1*at
        risk=close-stop
        take=close+1.5*risk
    if risk<=0 or close<=0 or take<=0 or not(.003<=risk/close<=.25):
        return None
    return {'strategy':rule['strategy'],'side':rule['side'],
            'stop':stop,'take':take,'close':close,'atr14':at,
            'bar_open_ms':curr['t'],'bar_close_ms':curr['t']+step,
            'threshold_pct':int(rule['threshold']*100),'hours':rule['hours'],
            'signal_type':'PAPER_RESEARCH_NOT_LIVE'}
