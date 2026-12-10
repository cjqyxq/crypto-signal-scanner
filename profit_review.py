"""Persistent shortlist of currently positive PAPER variants for a 15-close review."""
import json
from pathlib import Path
from datetime import datetime, timezone


def collect(latest, lab):
    groups = {
        'active': (latest.get('active_paper_scoreboard',{}).get('fresh_active',{}).get('by_strategy',{}),'net_r'),
        'all_main': (latest.get('paper_journal',{}),'net_r'),
        'experiments': (lab.get('strategies',{}),'net_r'),
        'selection': (latest.get('portfolio_selection_lab',{}).get('arms',{}),'net_r_selected'),
        'top_trader': (latest.get('top_traders_4h',{}).get('scores',{}),'total_r_20bp'),
    }
    trap=latest.get('trap_paper',{})
    if trap.get('strategy'):
        groups['trap']=({trap['strategy']:trap},'net_r')
    return {f'{source}/{name}':dict(source=source,model=name,stats=stats,
                                   net_r=stats.get(field,0),closed=stats.get('closed',0))
            for source,(models,field) in groups.items() for name,stats in models.items()}


def write(root, latest, lab):
    root=Path(root)
    path=root/'profit_review_watchlist.json'
    registry=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {
        'created_utc':datetime.now(timezone.utc).isoformat(),'target_closed':15,'variants':{}}
    current=collect(latest,lab)
    # Active cohort takes priority for progress. Entire-history positives remain references.
    for key,row in current.items():
        if row['net_r']>0 and row['closed']>0:
            registry['variants'].setdefault(key,dict(model=row['model'],source=row['source'],
                first_positive_scan=latest.get('generated_utc'),initial_closed=row['closed'],
                initial_net_r=row['net_r']))
    rows=[]
    for key,frozen in registry['variants'].items():
        row=current.get(key)
        item=dict(frozen)
        if row is None:
            item['status']='MISSING_CURRENT_REPORT'
        else:
            item.update(closed=row['closed'],net_r=row['net_r'],
                remaining=max(0,15-row['closed']),open=row['stats'].get('open',row['stats'].get('active_selected',0)),
                pending=row['stats'].get('pending',0))
            if row['source']=='all_main':
                item['status']='HISTORICAL_REFERENCE'
            else:
                item['status']='REVIEW_READY' if row['closed']>=15 else 'COLLECTING'
            item['positive_now']=row['net_r']>0
        rows.append(item)
    rows.sort(key=lambda r:(r['status']=='HISTORICAL_REFERENCE',r.get('remaining',999),r['model']))
    report=dict(source_scan=latest.get('generated_utc'),target_closed=15,variants=rows,
                automatic_live_activation=False,variants_overlap=True,
                selection_bias='Selected after positive results; 15 closes is preliminary review',
                historical_reference_excluded_from_progress=True)
    lines=['ПРОВЕРКА ПОЛОЖИТЕЛЬНЫХ PAPER-ВАРИАНТОВ ДО 15 ЗАКРЫТИЙ',
           'Отчёт сканера: '+str(report['source_scan']),
           'Положительный результат при включении в список. Убыточные варианты остаются в отчёте.',
           '15 закрытий — предварительный разбор. У вариантов бывают общие сделки.', '']
    for row in rows:
        lines.append(f"{row['source']} / {row['model']} | {row.get('closed','?')}/15 | "
                     f"R {row.get('net_r','?')} | осталось {row.get('remaining','?')} | {row['status']}")
    lines+=['','active — действующая исследовательская выборка; selection — варианты отбора портфеля;',
            'experiments — новые эксперименты; top_trader — отдельный журнал стратегий;',
            'all_main — историческая справка, исключена из подсчёта прогресса.',
            'Периоды, цели и моделирование издержек различаются между источниками.']
    for name,data in (('profit_review_watchlist.json',registry),('profit_review_latest.json',report)):
        dest=root/name
        tmp=dest.with_suffix('.tmp')
        tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        tmp.replace(dest)
    dest=root/'PROFIT_REVIEW.txt'
    tmp=dest.with_suffix('.tmp')
    tmp.write_text('\n'.join(lines)+'\n',encoding='utf-8')
    tmp.replace(dest)
    return report
