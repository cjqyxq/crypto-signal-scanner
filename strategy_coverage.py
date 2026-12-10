"""Audit coverage of every named deployed strategy in each scan.
No absent rule is silently marked as checked. 30 closed PAPER per model.
"""
from research_probes import NAMES as RESEARCH_NAMES
from smc_probes import NAMES as SMC_NAMES
from smart_money_radar import NAMES as SMR_NAMES
from extra_probes import EXTRA_NAMES
from oi_research import MODELS as OI_NAMES
from weak_short_paper import NAMES as WEAK_SHORT_NAMES
from top_trader_paper import MODELS as TOP_MODELS
from paper_journal import HOLDS
from strategy_quarantine import DISABLED as DISABLED_STRATEGIES, status as quarantine_status
from bull_long_regime import ALIAS_NAMES as BULL_LONG_ALIASES

LIMIT_TRAP='NEAR_TRAP_LONG_10PCT_72H_1ATR'
RESEARCH_NOT_RECONSTRUCTED={
    'PHOENIX_2_0_FULL':'Frozen full Phoenix 2.0 confirmation, BTC regime and volume specification not reconstructed in this repository; proxy arms separately monitored',
    'LEADER_GROWTH_ORIGINAL':'Historical Leader Growth exact rule and benchmark not available; relative-strength proxy monitored separately',
    'RESISTANCE_BOUNCE_ORIGINAL':'Discretionary resistance zone not mechanically defined; two proxy arms monitored separately',
    'HOLY_GRAIL_EMA20_ADX14_ORIGINAL':'Historical ADX rising + EMA20 setup exact implementation not yet reproduced; do not claim as checked',
    'TOP_TRADERS_64_GRID':'64 historical variants are not all deployed. Four frozen variants are scanned, remainder require the historical backtest source',
    'PHOENIX_15M_ORIGINAL':'Complete 15m archival BingX history unavailable for rigorous two-year retest; 15m prospective MTF proxy is separate',
}
# These rules run under the named code paths on completed native BingX candles.
ACTIVE=tuple(dict.fromkeys(
    list(HOLDS)+list(TOP_MODELS)+[LIMIT_TRAP]+list(RESEARCH_NAMES)+list(EXTRA_NAMES)+list(OI_NAMES)+list(SMC_NAMES)+list(SMR_NAMES)))

def report(marketdata,snapshots,paper_journal,top_report,trap_report,
           checks,probe_diagnostics):
    found={x['strategy'] for x in checks if x.get('status') in ('CHECK_ERROR','UNVERIFIED_NATIVE_BINGX','UNVERIFIED_CMC_RANK_STALE')}
    relevant={s['strategy'] for z in snapshots for s in z.get('signals',[])}
    for z in paper_journal.get('trades',[]):relevant.add(z['strategy'])
    coverage=[]
    for name in ACTIVE:
        sources={'rule_code':'deployed','source':'BingX','live_enabled':False,'target_closed':30}
        statuses=probe_diagnostics.get(name,[])
        if name in RESEARCH_NAMES or name in EXTRA_NAMES or name in OI_NAMES or name in WEAK_SHORT_NAMES or name in SMC_NAMES or name in SMR_NAMES or name in BULL_LONG_ALIASES:
            if not statuses: status='DATA_UNAVAILABLE'
            elif 'CANDIDATE' in statuses:status='PAPER_CANDIDATE'
            elif all(x in ('DATA_UNAVAILABLE','INSUFFICIENT_OBSERVATIONS') for x in statuses):
                status='INSUFFICIENT_OBSERVATIONS' if 'INSUFFICIENT_OBSERVATIONS' in statuses else 'DATA_UNAVAILABLE'
            elif any(x in ('DATA_UNAVAILABLE','INSUFFICIENT_OBSERVATIONS') or
                     x.startswith('NATIVE_') or x.endswith(('UNALIGNED','NOT_CHECKED'))
                     for x in statuses):
                status='PARTIAL_DATA'
            else:status='CHECKED_NO_SIGNAL'
        elif name in TOP_MODELS:
            status='PAPER_ACTIVE' if top_report.get(name,{}).get('registered',0) else (
                   'CHECKED_NO_SIGNAL' if ('BTC','4h') in marketdata else 'DATA_UNAVAILABLE')
        elif name==LIMIT_TRAP:
            status='PAPER_ACTIVE' if trap_report.get('registered',0) else (
                   'CHECKED_NO_SIGNAL' if ('NEAR','1h') in marketdata else 'DATA_UNAVAILABLE')
        elif name=='KASKAD_SHORT_1H':
            status=next((x['status'] for x in checks if x['strategy']==name),'NOT_EVALUATED')
        elif name=='REVERSAL_LONG_4H_BINGX':
            status=next((x['status'] for x in checks if x['strategy']==name),'NOT_EVALUATED')
        else:
            # Generic signal() only executes for native frames if available.
            sym={'DOT_EMA_CROSS_SHORT':'DOT','SOL_BB_BREAK_LONG':'SOL','AVAX_RSI_RECOVERY_LONG':'AVAX'}.get(name)
            tf={'DOT_EMA_CROSS_SHORT':'1h','SOL_BB_BREAK_LONG':'1h','AVAX_RSI_RECOVERY_LONG':'4h'}.get(name)
            if sym:
                ok=(sym,tf) in marketdata
            elif name in ('CLAUDE_SHORT_4H_RESTORED','FLAG_SHORT_4H_PROXY'):
                ok=('BTC','4h') in marketdata
            elif name=='OP_CRASH10_72H_SHORT_PAPER':
                ok=('OP','1h') in marketdata
            elif name=='AAVE_CRASH5_72H_LONG_PAPER':
                ok=('AAVE','1h') in marketdata
            elif name.startswith('WATCH_'):
                ok=('BTC','4h') in marketdata and any(k[1]=='1h' for k in marketdata)
            else:
                ok=False
            status='PAPER_CANDIDATE' if name in relevant else ('CHECKED_NO_SIGNAL' if ok else 'DATA_UNAVAILABLE')
        completed=sum(z['status']=='closed' for z in paper_journal.get('trades',[]) if z['strategy']==name)
        if name in top_report:completed=top_report[name].get('closed',0)
        if name==LIMIT_TRAP:completed=trap_report.get('closed',0)
        if name in DISABLED_STRATEGIES:
            status=quarantine_status(name)
            sources['rule_code']='historical_rule_new_signals_disabled'
            sources['reason']='Fixed strategy_quarantine.py policy; history preserved'
        sources['new_candidates_allowed']=name not in DISABLED_STRATEGIES
        coverage.append({'strategy':name,**sources,'status':status,'closed':completed})
    for name,reason in RESEARCH_NOT_RECONSTRUCTED.items():
        coverage.append({'strategy':name,'rule_code':'not_reconstructed',
                         'status':'NOT_CHECKED_RULES_UNAVAILABLE',
                         'reason':reason,'closed':0,'target_closed':30,
                         'live_enabled':False})
    return coverage
