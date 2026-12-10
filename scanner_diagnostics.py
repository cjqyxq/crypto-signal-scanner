"""Read-only diagnostics over frozen decisions and existing PAPER ledgers."""
import json
from profit_review import write as write_profit_review
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from math import isfinite
from pathlib import Path

VERSION = 'SCANNER_DIAGNOSTICS_V1_20261128'
PORTFOLIO_KEY = 'directional_paper_portfolio_v1'
STEPS = {'15m':900000,'30m':1800000,'1h':3600000,'4h':14400000}
TERMINAL = {'closed','invalid','unverifiable'}

def number(x):
    return isinstance(x,(int,float)) and not isinstance(x,bool) and isfinite(x)

def outcomes(rows):
    closed = sorted((r for r in rows if r.get('status')=='closed' and number(r.get('net_r'))),
                    key=lambda r:(r.get('exit_ms') or 0,r['id']))
    values = [r['net_r'] for r in closed]
    equity=peak=dd=0
    for v in values:
        equity+=v; peak=max(peak,equity); dd=max(dd,peak-equity)
    loss=-sum(v for v in values if v<0)
    return dict(records=len(rows),closed=len(closed),wins=sum(v>0 for v in values),
                win_rate_pct=round(100*sum(v>0 for v in values)/len(values),2) if values else None,
                net_r=round(equity,6),profit_factor=round(sum(v for v in values if v>0)/loss,4) if loss else None,
                max_closed_drawdown_r=round(dd,6),statuses=dict(Counter(r.get('status','missing') for r in rows)))

def execution(rows):
    delays=[]; observations=[]; moves=[]; fees=[]; slips=[]
    cancellations=Counter(); valid=0; incomplete=0
    for r in rows:
        if r.get('status') in ('invalid','unverifiable'):
            cancellations[r.get('reason') or 'unknown']+=1
        step=STEPS.get(r.get('frame'))
        if not step or r.get('entry_policy')!='OBSERVED_NEXT_FUTURE_OPEN':
            continue
        close=r.get('signal_open_ms',0)+step
        observed=r.get('registered_at_ms')
        if number(observed): observations.append((observed-close)/60000)
        entry=r.get('entry'); ref=r.get('reference_close'); entry_ms=r.get('entry_ms')
        if not all(number(v) for v in (entry,ref,entry_ms)) or min(entry,ref)<=0:
            continue
        sign=1 if r['side']=='LONG' else -1
        slip=r.get('slippage_each_side',.0005)
        # Remove modeled entry slippage to isolate market movement during delay.
        raw_open=entry/(1+sign*slip)
        delays.append((entry_ms-close)/60000)
        moves.append(sign*(raw_open/ref-1)*10000)  # positive is adverse
        if r.get('status')!='closed': continue
        exit_price=r.get('exit'); stop=r.get('stop'); fee=r.get('fee_each_side',.0005)
        if not all(number(v) for v in (exit_price,stop,fee,slip)) or abs(entry-stop)<=0:
            incomplete+=1; continue
        risk=abs(entry-stop); raw_exit=exit_price/(1-sign*slip)
        fees.append(fee*(entry+exit_price)/risk)
        slips.append((abs(entry-raw_open)+abs(exit_price-raw_exit))/risk)
        valid+=1
    avg=lambda xs:round(sum(xs)/len(xs),4) if xs else None
    return dict(timestamped_entries=len(delays),mean_signal_to_entry_minutes=avg(delays),
                mean_signal_to_detection_minutes=avg(observations),
                mean_adverse_market_move_before_entry_bps=avg(moves),
                closed_with_cost_decomposition=valid,incomplete_closed_cost_records=incomplete,
                fee_r=round(sum(fees),6),modeled_slippage_r=round(sum(slips),6),
                invalid_or_unverifiable_reasons=dict(cancellations),funding_included=False,
                costs_already_in_net_r=True,slippage_is_modeled_not_observed=True)

def build(state,paper,latest,lab,now_ms):
    raw={r['id']:r for r in paper.get('trades',[])}
    events=state.get(PORTFOLIO_KEY,{}).get('events',[])
    # First frozen allocator decision only; avoid double-counting repeated reports.
    first={}
    for e in events: first.setdefault(e['id'],e)
    groups=defaultdict(list); selected=[]
    for e in first.values():
        r=raw.get(e['id'],dict(id=e['id'],status='missing'))
        if e['decision']=='SELECTED': selected.append(r)
        else: groups[e['decision']].append(r)
    blocked={reason:dict(outcomes(rows),execution=execution(rows)) for reason,rows in sorted(groups.items())}
    by_model={}
    for model in sorted({e['strategy'] for e in first.values()}):
        rows=[raw.get(e['id'],dict(id=e['id'],status='missing')) for e in first.values()
              if e['strategy']==model and e['decision']!='SELECTED']
        by_model[model]=outcomes(rows)
    selected_stats=outcomes(selected)
    active={}
    legacy=list(state.get('paper_portfolio_pilot_v1',{}).get('selected',[]))
    legacy += [e for e in state.get('paper_selection_lab_v1',{}).get('arms',{}).get('COUNCIL_V3',{}).get('events',[])
               if e.get('decision')=='SELECTED']
    for e in legacy+[e for e in first.values() if e['decision']=='SELECTED']:
        status=raw.get(e['id'],{}).get('status','missing')
        if status in TERMINAL: continue
        risk=e.get('risk_pct')
        if not number(risk) or risk<0: risk=None
        previous=active.get(e['id'])
        if previous is None or (risk is not None and (previous['risk_pct'] is None or risk>previous['risk_pct'])):
            active[e['id']]=dict(id=e['id'],symbol=e['symbol'],risk_pct=risk,status=status)
    exposure=defaultdict(float)
    for e in active.values():
        if e['risk_pct'] is not None: exposure[e['symbol']]+=e['risk_pct']
    closed_events=sorted((e for e in first.values() if e['decision']=='SELECTED'
                          and raw.get(e['id'],{}).get('status')=='closed'),key=lambda e:raw[e['id']].get('exit_ms') or 0)
    pnl=[e.get('modeled_pnl_pct_fixed_reference') for e in closed_events]
    pnl_complete=all(number(v) for v in pnl)
    equity=peak=dd=0
    if pnl_complete:
        for v in pnl: equity+=v; peak=max(peak,equity); dd=max(dd,peak-equity)
    return dict(version=VERSION,generated_ms=now_ms,source_scan=latest.get('generated_utc'),live_enabled=False,
        portfolio=dict(selected_stats,execution=execution(selected),
            modeled_pnl_pct_fixed_reference=round(equity,6) if pnl_complete else None,
            max_closed_drawdown_pct_fixed_reference=round(dd,6) if pnl_complete else None,
            minimum_closed_for_review=15,remaining_to_review=max(0,15-selected_stats['closed']),
            review_count_reached=selected_stats['closed']>=15,automatic_live_activation=False),
        risk=dict(current_paper_per_trade_cap_pct=1,current_paper_total_cap_pct=2,
            future_live_pilot_per_trade_pct=2,future_live_pilot_total_cap_pct=4,
            future_policy_active=False,pending_included=True,missing_records_keep_reservations=True,
            active_reservations=list(active.values()),reserved_risk_pct=round(sum(exposure.values()),6),
            unknown_risk_records=sum(e['risk_pct'] is None for e in active.values()),
            by_symbol_pct=dict(exposure),correlation_note='All coins share one total cap; no measured correlation model'),
        rejected=dict(by_first_reason=blocked,by_strategy=by_model,
            interpretation='Existing raw PAPER outcomes, not executable missed profit or causal proof of a bad filter',
            scope='Registered and first-screened directional portfolio candidates; pre-registration rejects are not covered'),
        execution_by_strategy={name:execution([r for r in paper.get('trades',[]) if r.get('strategy')==name])
                               for name in sorted({r['strategy'] for r in paper.get('trades',[])})},
        experiments=lab,active_research=latest.get('active_paper_scoreboard',{}).get('fresh_active',{}).get('totals_descriptive_not_portfolio',{}),
        archive=latest.get('active_paper_scoreboard',{}).get('disabled_archive',{}).get('totals_descriptive_not_portfolio',{}),
        long_funnel=latest.get('long_funnel',{}),research_r_is_not_portfolio_return=True)

def write(root,state,paper,latest,now_ms):
    root=Path(root); lab_path=root/'strategy_lab_latest.json'
    lab=json.loads(lab_path.read_text(encoding='utf-8')) if lab_path.exists() else {'status':'NOT_INITIALIZED'}
    report=build(state,paper,latest,lab,now_ms)
    report['profit_review'] = write_profit_review(root,latest,lab)
    report['vwap_execution_study']=latest.get('vwap_execution_study',{})
    p=report['portfolio']; risk=report['risk']
    stamp=report['source_scan']
    if stamp:
        stamp=datetime.fromisoformat(stamp.replace('Z','+00:00')).astimezone(timezone(timedelta(hours=3))).strftime('%d.%m.%Y %H:%M:%S МСК')
    lines=['ЛОКАЛЬНЫЙ СКАНЕР — БУМАЖНЫЙ ОТЧЁТ',f"Последний проход: {stamp}",
        f"Основной портфель: {p['closed']}/15 закрытых; до проверки осталось {p['remaining_to_review']}.",
        f"Прибыльных: {p['wins']}; результат R: {p['net_r']}; модельный результат к фиксированному депозиту, %: {p['modeled_pnl_pct_fixed_reference']}",
        f"Текущий PAPER-риск: 1% на сделку / 2% суммарно. Занято: {risk['reserved_risk_pct']}%, включая ожидающие входа.",
        'Будущий реальный пилот: 2% на сделку / 4% суммарно. НЕ АКТИВЕН. Автоматического запуска нет.',
        '', 'ОТКЛОНЁННЫЕ КАНДИДАТЫ — независимые PAPER-результаты, не упущенная прибыль портфеля']
    for reason,stats in report['rejected']['by_first_reason'].items():
        lines.append(f"{reason}: всего={stats['records']}, закрыто={stats['closed']}, результат R={stats['net_r']}, статусы={stats['statuses']}")
    council=latest.get('portfolio_selection_lab',{}).get('arms',{}).get('COUNCIL_V3',{})
    report['council_v3'] = council
    relaxed=latest.get('portfolio_selection_lab',{}).get('arms',{}).get('COUNCIL_V3_NO_PRIMARY',{})
    report['council_v3_no_primary']=relaxed
    lines+=['', 'COUNCIL V3 — прежние правила отбора',
            f"Закрыто: {council.get('closed',0)}/15; результат R: {council.get('net_r_selected',0)}; открытых и ожидающих: {council.get('active_selected',0)}.",
            'PAPER-риск 1% на сделку, максимум 2% суммарно.',
            '', 'COUNCIL V3 без предварительного фильтра — отдельная PAPER-проверка',
            f"Закрыто: {relaxed.get('closed',0)}/15; результат R: {relaxed.get('net_r_selected',0)}; активных: {relaxed.get('active_selected',0)}.",
            '', 'ЭКСПЕРИМЕНТЫ — отдельный журнал']
    for name,stats in lab.get('strategies',{}).items():
        lines.append(f"{name}: закрыто={stats['closed']}, открыто={stats['open']}, ожидают={stats['pending']}, результат R={stats['net_r']}")
    lines+=['',f"Активные исследования: {report['active_research']}",f"Архив: {report['archive']}",
            '', 'Задержки входа, издержки, причины отмен и режимы BTC: scanner_diagnostics.json',
            'Комиссии и модельное проскальзывание уже включены в результат R. Funding не учтён.',
            'Сумма результатов пересекающихся исследовательских сделок не равна доходности портфеля.']
    for name,data in (('scanner_diagnostics.json',json.dumps(report,ensure_ascii=False,indent=2)),
                      ('SCANNER_REPORT.txt','\n'.join(lines))):
        destination=root/name; tmp=destination.with_suffix('.tmp')
        tmp.write_text(data+'\n',encoding='utf-8'); tmp.replace(destination)
    return dict(version=VERSION,report_file='SCANNER_REPORT.txt',details_file='scanner_diagnostics.json',
                closed_towards_review=p['closed'],minimum_closed_for_review=15,
                remaining_to_review=p['remaining_to_review'],live_enabled=False)
