"""Telegram allowlist and prospective target experiments for positive PAPER models."""
import json
from pathlib import Path
from paper_journal import (
    register, advance, summary, HOLDS, TARGET_POLICY, FULL_STOP_POLICY, target_2r,
)
from active_paper_scoreboard import EPOCH_MS


def paper_signal_text(row, portfolio_selected):
    title = ('🧪 论文 · 入选作品集' if portfolio_selected
             else '🧪 论文 · 研究候选人')
    if row.get('target_policy') == FULL_STOP_POLICY:
        target = '计划中 止盈 2:1 至全损 止损 并有费用和资金储备。'
    elif row.get('reward_to_stop_ratio') == 1:
        target = '计划中 止盈 1:1 建模 止损 与佣金和滑点。'
    elif row.get('target_policy') == TARGET_POLICY:
        target = f"计划目标 {row.get('target_net_r', 2):g}R 从远处看 入场 最多 止损."
    else:
        target = '固定价格目标 信号.'
    return '\n'.join([title, f"{row['symbol']} {row['side']} · {row['frame']}", row['strategy'],
        f"价格 信号 {row['reference_close']:.8g} · 止损 {row['stop']:.8g} · 地标 止盈 {row['take']:.8g}",
        target, '型号 入场 预计未来 K线.'])


def positive_models(root, paper, lab, selection):
    watch=json.loads((Path(root)/'profit_review_watchlist.json').read_text(encoding='utf-8'))
    rows=paper.get('trades',[])
    lab_rows=lab.get('trades',[])
    allowed=set()
    for row in watch['variants'].values():
        name=row['model']; source=row['source']
        if source=='active':
            sample=[t for t in rows if t['strategy']==name and t.get('entry_policy')=='OBSERVED_NEXT_FUTURE_OPEN'
                    and (t.get('registered_at_ms') or 0)>=EPOCH_MS]
        elif source=='experiments':
            sample=[t for t in lab_rows if t['strategy']==name]
        else:
            continue
        if sum(t.get('net_r') or 0 for t in sample if t['status']=='closed')>0:
            allowed.add(name)
    positive_arms={name for name,s in selection.get('arms',{}).items() if s.get('net_r_selected',0)>0}
    # Explicit user-requested smaller-target retest, labeled research until validated.
    allowed.discard('ROLLING_LAB_VWAP_BASE_SHORT_15M')
    allowed.discard('ROLLING_LAB_VWAP_COMPACT_SHORT_15M')
    allowed.add('ROLLING_LAB_VWAP_BALANCED_SHORT_15M')
    return allowed,positive_arms


def prepare(root,paper,lab,fresh_ids,selection,state,council_paper,market,now,top_new=(),top_report=None,
            vwap_execution_report=None, *, portfolio_selected_ids=()):
    allowed,arms=positive_models(root,paper,lab,selection)
    path=Path(root)/'target_tuning_log.json'
    journal=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'trades':[]}
    for trade in journal['trades']:
        HOLDS.setdefault(trade['strategy'],trade['tuning_hold_bars'])
    advance(journal,market)
    chosen={}
    for r in paper['trades']:
        if r['id'] in fresh_ids and r['strategy'] in allowed and r.get('primary_regime_eligible'):
            chosen[r['id']]=dict(r)
    for r in lab.get('trades',[]):
        if r['strategy'] in allowed and r.get('registered_at_ms',0)>=state.get('profit_signal_last_scan_ms',now):
            chosen[r['id']]=dict(r)
    raw={r['id']:r for r in paper['trades']}
    selected_ids=set(portfolio_selected_ids)
    council={r['id']:r for r in council_paper['trades']}
    for arm in arms:
        if arm=='COUNCIL_V3_NO_PRIMARY':
            events=state.get('council_no_primary_v1',{}).get('arms',{}).get('COUNCIL_V3',{}).get('events',[])
            relaxed_path=Path(root)/'council_no_primary_targets.json'
            source_rows=json.loads(relaxed_path.read_text(encoding='utf-8'))['trades'] if relaxed_path.exists() else []
            arm_raw={row['id']:row for row in source_rows}
        else:
            events=state.get('paper_selection_lab_v1',{}).get('arms',{}).get(arm,{}).get('events',[])
            arm_raw=council if arm=='COUNCIL_V3' else raw
        for event in events:
            if event['id'] not in fresh_ids or event['decision']!='SELECTED':continue
            r=arm_raw.get(event['id'])
            if r:
                chosen.setdefault(r['id'],dict(r))
                chosen[r['id']].setdefault('selection_arms',[]).append(arm)
    notifications=[]
    for setup in top_new:
        if (top_report or {}).get(setup['strategy'],{}).get('total_r_20bp',0)<=0:continue
        key='PROFIT_TOP:'+setup['id']
        if key not in state['notified']:
            notifications.append((key,'\n'.join(['🧪 非真实交易',
                f"{setup['symbol']} {setup['side']} · {setup['strategy']}",
                f"价格 信号 {setup['signal_close']}; 止损 {setup['stop']}",
                '研究 信号。记录在纸质日记中。'])))
    for r in chosen.values():
        if r['status']!='pending' or now>=r.get('earliest_entry_ms',0):continue
        for target in (1.,1.5,2.,3.):
            model=f"ROLLING_TUNE_{r['strategy']}_R{target}"
            hold=HOLDS[r['strategy']];HOLDS[model]=hold
            c=dict(r,strategy=model,paper_target_policy=TARGET_POLICY,paper_target_net_r=target,
                   paper_slippage_each_side=r.get('slippage_each_side',.0005))
            c['take']=target_2r(r['reference_close'],r['stop'],r['side'],c['paper_slippage_each_side'],target_net_r=target)
            if register(journal,c):
                journal['trades'][-1]['tuning_hold_bars']=hold
                journal['trades'][-1]['source_model']=r['strategy']
        key='PROFIT_SIGNAL:'+r['id']
        # A selected candidate shows its main-journal levels, even if a
        # comparison arm generated the notification.
        portfolio_row = raw.get(r['id']) if r['id'] in selected_ids else None
        text=paper_signal_text(portfolio_row or r, portfolio_row is not None)
        if (r['strategy'] == 'OI_PRICE_EXPANSION_PROXY_SHORT_1H'
                and r['strategy'] in allowed and r['side'].upper() == 'SHORT'
                and raw.get(r['id'], {}).get('primary_regime_eligible')):
            text = ('手册候选人入场 · OI Expansion SHORT\n' + text
                    + '\n杠杆5倍。 保证金 高达 10%，计划风险 止损 高达 2% 本金.'
                    + '\n之前 入场 从莫斯科时间00:00开始查看整个期货账户。 '
                    '两个 入场 每天。第三次是在两次完全关闭的交易之后， '
                    '扣除费用后，每家公司都实现盈利。该限制是手动检查的。')
        if r['strategy']=='ROLLING_LAB_VWAP_BALANCED_SHORT_15M':
            continue
        if key not in state['notified']: notifications.append((key,text))
        if r.get('entry_guard') and notifications and notifications[-1][0]==key:
            guard=r['entry_guard'];drift=guard['initial_risk']*guard['max_abs_drift_r']
            text+='\n'+f"价格容忍度 入场: {r['reference_close']-drift:.8g}–{r['reference_close']+drift:.8g}。超出范围 入场 被取消。"
            notifications[-1]=(key,text)
    scores=summary(journal)
    risk_comparison={name:{str(risk):dict(summed_independent_return_pct=round(s['net_r']*risk,5),
        closed_drawdown_pct=round(s['max_closed_dd_r']*risk,5)) for risk in (.5,1,2)} for name,s in scores.items()}
    for dest,data in ((path,journal),(Path(root)/'target_tuning_latest.json',dict(
        generated_ms=now,strategies=scores,risk_scenarios_pct=[.5,1,2],risk_comparison=risk_comparison,
        risk_note='Normalized independent model outcomes; aggregate exposure needs allocation',
        funding_included=False,live_enabled=False)),(Path(root)/'telegram_profit_policy.json',dict(
        generated_ms=now,allowed_models=sorted(allowed),allowed_selection_arms=sorted(arms),
        paper_only=True,portfolio_label_requires_selection=True,
        experimental_notifications_enabled=True,
        balanced_vwap_requires_entry_and_book_check=True,
        automatic_orders_enabled=False,
        other_scanner_notifications_suppressed=True))):
        tmp=dest.with_suffix('.tmp'); tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');tmp.replace(dest)
    state['profit_signal_last_scan_ms']=now
    return notifications
