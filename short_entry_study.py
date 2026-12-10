"""Prospective matched entry comparison and unique-candle filter counts."""
import json
from collections import Counter
from pathlib import Path
from paper_journal import register,advance,summary,HOLDS,with_2r_policy

BASES={'ROLLING_LAB_VWAP_BASE_SHORT_15M':'ROLLING_ENTRY_RETEST_SHORT_15M',
       'SWEEP_LAB_BASE_SHORT_1H':'SWEEP_ENTRY_RETEST_SHORT_1H'}
HOLDS.update({model:48 if model.endswith('15M') else 12 for model in BASES.values()})
STEPS={'15m':900000,'1h':3600000}


class Study:
    def __init__(self,root):
        self.root=Path(root)
        self.path=self.root/'short_entry_study_log.json'
        self.state=json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {
            'counts':{},'last':{},'setups':[],'trades':[]}

    def observe(self,family,symbol,candle,stages):
        key=family+'|'+symbol
        if self.state['last'].get(key,-1)>=candle:return
        self.state['last'][key]=candle
        counts=self.state['counts'].setdefault(family,{})
        for stage,passed in stages.items():
            if passed:counts[stage]=counts.get(stage,0)+1

    def update(self,new_baselines,baseline_rows,market,now):
        advance(self.state,market)
        known={s['id'] for s in self.state['setups']}
        raw={r['id']:r for r in baseline_rows}
        for c in new_baselines:
            if c['strategy'] not in BASES:continue
            identifier=f"{c['symbol']}:{c['frame']}:{c['strategy']}:{c['signal_open_ms']}"
            if identifier in known:continue
            step=STEPS[c['frame']]
            self.state['setups'].append(dict(id=identifier,candidate=c,state='WAITING',
                earliest_observable_bar=((c['registered_at_ms']//step)+1)*step,
                last=c['signal_open_ms'],bars_checked=0))
            known.add(identifier)
        for setup in self.state['setups']:
            if setup['state']!='WAITING':continue
            c=setup['candidate'];step=STEPS[c['frame']]
            for b in market.get((c['symbol'],c['frame']),[]):
                if b['t']<=setup['last']:continue
                if b['t']!=setup['last']+step:
                    setup['state']='DATA_GAP';break
                setup['last']=b['t']
                if b['h']>=c['stop'] or b['l']<=c['take']:
                    setup['state']='SETUP_TOUCHED_BEFORE_RETEST';break
                if b['t']<setup['earliest_observable_bar']:continue
                setup['bars_checked']+=1
                level=c['comparison_retest_level']
                if b['h']>=level and b['c']<level and b['c']<b['o']:
                    if now>=b['t']+2*step:
                        setup['state']='CONFIRMATION_OBSERVED_TOO_LATE';break
                    proposal=dict(c,strategy=BASES[c['strategy']],signal_open_ms=b['t'],
                                  registered_at_ms=now,reference_close=b['c'])
                    proposal=with_2r_policy(proposal)
                    audit={}
                    if register(self.state,proposal,audit=audit):
                        self.state['trades'][-1]['source_signal_id']=setup['id']
                        setup['state']='RETEST_REGISTERED'
                    else:setup['state']='REGISTRATION_'+audit.get('reason','FAILED')
                    break
                if setup['bars_checked']>=3:
                    setup['state']='EXPIRED_3_BARS';break
        matches=[]
        for trade in self.state['trades']:
            base=raw.get(trade['source_signal_id'])
            if base and base['status']=='closed' and trade['status']=='closed':
                matches.append((base,trade))
        immediate=[raw[s['id']] for s in self.state['setups'] if s['id'] in raw]
        report=dict(generated_ms=now,funnel=self.state['counts'],
            units='Unique observed symbol/model/closed-candle; quality and trend are alternative branches',
            setups=len(self.state['setups']),retest_states=dict(Counter(s['state'] for s in self.state['setups'])),
            immediate=summary({'trades':immediate}),retest=summary(self.state),paired_closed=len(matches),
            paired_immediate_net_r=round(sum(b['net_r'] for b,t in matches),6),
            paired_retest_net_r=round(sum(t['net_r'] for b,t in matches),6),
            retest_window_bars=3,fee_each_side=.0005,slippage_each_side=.0005,funding_included=False,
            target_net_r=2,live_enabled=False)
        for path,data in ((self.path,self.state),(self.root/'short_entry_study_latest.json',report)):
            tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');tmp.replace(path)
        return report
