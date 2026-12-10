"""Matched prospective VWAP entry, book and timed-exit PAPER comparisons."""
import json
from collections import Counter
from math import isfinite
from pathlib import Path
from paper_journal import HOLDS,register,advance,summary,with_2r_policy

SOURCE='ROLLING_LAB_VWAP_BALANCED_SHORT_15M'
ARMS={
    'CONTROL':('ROLLING_VWAP_EXEC_CONTROL_SHORT_15M',48),
    'ENTRY_GUARD':('ROLLING_VWAP_EXEC_GUARD_SHORT_15M',48),
    'BOOK':('ROLLING_VWAP_EXEC_BOOK_SHORT_15M',48),
    'GUARD_AND_BOOK':('ROLLING_VWAP_EXEC_BOTH_SHORT_15M',48),
    'TIME_1H':('ROLLING_VWAP_EXEC_TIME1H_SHORT_15M',4),
    'TIME_2H':('ROLLING_VWAP_EXEC_TIME2H_SHORT_15M',8),
    'TIME_4H':('ROLLING_VWAP_EXEC_TIME4H_SHORT_15M',16),
}
HOLDS.update({name:hold for name,hold in ARMS.values()})


def fresh_sources(lab,scan_started,now):
    return [r for r in lab.get('trades',[]) if r.get('strategy')==SOURCE
            and r.get('status')=='pending' and scan_started<=r.get('registered_at_ms',0)<=now
            and now<r.get('earliest_entry_ms',0)]


def book_grade(row,book,now):
    if not book or book.get('status')!='OK' or book.get('source')!='BingX':
        return 'BOOK_UNAVAILABLE'
    timestamp=book.get('observed_ms')
    if not isinstance(timestamp,int) or not row['registered_at_ms']<=timestamp<=now or now-timestamp>120000:
        return 'BOOK_STALE_OR_BEFORE_SIGNAL'
    fields=('spread_bps','bid_depth_within_0_5pct_usdt','ask_depth_within_0_5pct_usdt',
            'buy_sweep_cost_bps','sell_sweep_cost_bps','best_bid','best_ask')
    if not all(isinstance(book.get(k),(float,int)) and isfinite(book[k]) for k in fields):
        return 'BOOK_INCOMPLETE'
    if not 0<book['best_bid']<book['best_ask']:
        return 'BOOK_INVALID_QUOTES'
    if not 0<=book['spread_bps']<=10:
        return 'SPREAD_OVER_10_BPS'
    if min(book['bid_depth_within_0_5pct_usdt'],book['ask_depth_within_0_5pct_usdt'])<500:
        return 'DEPTH_BELOW_500_USDT'
    if not 0<=min(book['buy_sweep_cost_bps'],book['sell_sweep_cost_bps']):
        return 'BOOK_INVALID_SWEEP'
    if max(book['buy_sweep_cost_bps'],book['sell_sweep_cost_bps'])>5:
        return 'SWEEP_OVER_MODELED_5_BPS'
    move_bps=(row['reference_close']-row['take'])/row['reference_close']*10000
    modeled_cost=2*(row.get('fee_each_side',.0005)+row.get('slippage_each_side',.0005))*10000
    if move_bps<3*modeled_cost:
        return 'TARGET_TOO_CLOSE_TO_COSTS'
    return 'PASS'


def entry_snapshot_allowed(row,book):
    if not book or not isinstance(book.get('best_bid'),(int,float)):
        return False
    risk=abs(row['reference_close']-row['stop'])
    price=book['best_bid']
    return price>0 and abs(price-row['reference_close'])<=.25*risk and price<row['stop']


def update(root,lab,market,books,scan_started,now):
    root=Path(root);path=root/'vwap_execution_study_log.json'
    doc=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'trades':[],'observations':[]}
    advance(doc,market)
    seen={r['source_id'] for r in doc['observations']}
    current={}
    for row in fresh_sources(lab,scan_started,now):
        if row['id'] in seen:continue
        book=books.get(row['symbol'])
        grade=book_grade(row,book,now)
        snapshot_ok=entry_snapshot_allowed(row,book)
        item=dict(source_id=row['id'],symbol=row['symbol'],observed_ms=now,
                  book_status=grade,book_observed_ms=(book or {}).get('observed_ms'),
                  entry_snapshot_allowed=snapshot_ok,arms={})
        risk=abs(row['reference_close']-row['stop'])
        for arm,(model,hold) in ARMS.items():
            if arm in ('BOOK','GUARD_AND_BOOK') and grade!='PASS':
                item['arms'][arm]=grade;continue
            if arm=='GUARD_AND_BOOK' and not snapshot_ok:
                item['arms'][arm]='QUOTE_OUTSIDE_ENTRY_RANGE';continue
            c=dict(row,strategy=model,paper_slippage_each_side=row.get('slippage_each_side',.0005),
                   paper_reward_to_stop_ratio=row['reward_to_stop_ratio'])
            if arm in ('ENTRY_GUARD','GUARD_AND_BOOK'):
                c['entry_guard']=dict(version='VWAP_15M_ENTRY_V1',initial_risk=risk,
                    max_abs_drift_r=.25,min_remaining_risk_ratio=.5,
                    min_stop_fraction=.003,max_stop_fraction=.20)
            audit={}
            if register(doc,with_2r_policy(c),audit=audit):
                doc['trades'][-1].update(source_signal_id=row['id'],study_arm=arm,
                    study_observed_ms=now,book_observation=book)
                item['arms'][arm]='REGISTERED'
            else:item['arms'][arm]=audit.get('reason','REGISTRATION_FAILED')
        doc['observations'].append(item);seen.add(row['id']);current[row['id']]=item
    scores=summary(doc)
    report=dict(generated_ms=now,source_model=SOURCE,source_signals=len(doc['observations']),
        current_decisions=current,arms={arm:scores.get(model,dict(closed=0,net_r=0,open=0,pending=0))
                                      for arm,(model,hold) in ARMS.items()},
        book_statuses=dict(Counter(o['book_status'] for o in doc['observations'])),
        entry_guard='Maximum entry drift 0.25 signal risk, at least half the initial stop distance',
        book_thresholds=dict(max_spread_bps=10,min_depth_each_side_usdt=500,max_sweep_bps=5,
                             min_target_to_modeled_cost=3,measured_notional_usdt=100),
        max_holding_bars={arm:hold for arm,(model,hold) in ARMS.items()},
        funding_included=False,book_is_observation_not_fill=True,live_enabled=False)
    # Compare only the same sources closed in both arms. Unmatched signals remain visible.
    by_source={}
    for trade in doc['trades']:
        by_source.setdefault(trade['source_signal_id'],{})[trade['study_arm']]=trade
    report['paired_against_control']={}
    for arm in ARMS:
        if arm=='CONTROL':continue
        pairs=[(group['CONTROL'],group[arm]) for group in by_source.values()
               if group.get('CONTROL',{}).get('status')=='closed' and group.get(arm,{}).get('status')=='closed']
        report['paired_against_control'][arm]=dict(closed_pairs=len(pairs),
            control_net_r=round(sum(a['net_r'] for a,b in pairs),6),
            variant_net_r=round(sum(b['net_r'] for a,b in pairs),6))
    lines=['VWAP — ВХОД, СТАКАН И ВРЕМЯ ВЫХОДА',f"Исходных сигналов: {report['source_signals']}",
           'Контроль и альтернативы используют один набор новых исходных сигналов.']
    for arm,s in report['arms'].items():
        lines.append(f"{arm}: закрыто {s['closed']}, R {s['net_r']}, открыто {s['open']}, ожидают {s['pending']}")
    lines+=['','Стакан оценивается на условный объём 100 USDT.',
            'Выход через 1/2/4 часа считается от модельного входа. Стоп и тейк действуют раньше тайм-аута.',
            'Комиссия и модельное проскальзывание учтены. Funding не учтён.']
    for dest,data in ((path,doc),(root/'vwap_execution_study_latest.json',report)):
        tmp=dest.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');tmp.replace(dest)
    dest=root/'VWAP_EXECUTION_REPORT.txt';tmp=dest.with_suffix('.tmp')
    tmp.write_text('\n'.join(lines)+'\n',encoding='utf-8');tmp.replace(dest)
    return report
