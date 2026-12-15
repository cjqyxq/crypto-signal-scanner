"""Prospective entry quotes and matched paper exits for balanced VWAP shorts."""
import json
from collections import Counter
from pathlib import Path

from paper_journal import advance, summary, required_target_r, target_2r, HOLDS
from vwap_execution_study import book_grade, entry_snapshot_allowed

STEP = 900000
MODELS = {hours: f'VWAP_QUOTE_SHORT_15M_{hours}H' for hours in (12, 1, 2, 4)}
HOLDS.update({name: hours * 4 for hours, name in MODELS.items()})


def save(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def load(root):
    path = root / 'vwap_quote_log.json'
    if path.exists():
        return json.loads(path.read_text(encoding='utf-8'))
    return dict(trades=[], setups={})


def due_symbols(doc, now):
    return {r['symbol'] for r in doc['setups'].values() if r['decision']=='WAIT'
            and r['earliest_entry_ms'] <= now < r['earliest_entry_ms'] + STEP}


def update(root, doc, fresh, market, books, now):
    for row in fresh:
        doc['setups'].setdefault(row['id'], dict(row, decision='WAIT'))
    for row in doc['setups'].values():
        start = row['earliest_entry_ms']
        if row['decision'] != 'WAIT' or now < start:
            continue
        if now >= start + STEP:
            row['decision'] = 'EXPIRED'
            continue
        bars = market.get((row['symbol'], '15m'), [])
        prior = [b for b in bars if row['signal_open_ms'] < b['t'] < start]
        expected = list(range(row['signal_open_ms'] + STEP, start, STEP))
        if [b['t'] for b in prior] != expected:
            row['decision'] = 'MISSING_HISTORY'
            continue
        if any(b['h'] >= row['stop'] or b['l'] <= row['take'] for b in prior):
            row['decision'] = 'TOUCHED_BEFORE_ENTRY'
            continue
        book = books.get(row['symbol']) or {}
        grade = book_grade(row, book, now)
        if grade != 'PASS' or book['observed_ms'] < start:
            row['decision'] = grade if grade != 'PASS' else 'EARLY_BOOK'
            continue
        slip = row['slippage_each_side']
        entry = book['best_bid'] * (1-slip)
        if not entry_snapshot_allowed(row, book) or not entry_snapshot_allowed(row, {'best_bid':entry}):
            row['decision'] = 'PRICE_DRIFT'
            continue
        ratio = required_target_r(entry,row['stop'],'SHORT',slip)
        take = target_2r(entry,row['stop'],'SHORT',slip,target_net_r=ratio)
        grade = book_grade(dict(row,reference_close=entry,take=take), book,now)
        if grade != 'PASS':
            row['decision'] = grade
            continue
        row.update(decision='ENTERED', book=book, entry=entry, entry_take=take)
        for hours, model in MODELS.items():
            doc['trades'].append(dict(row,id=model+':'+row['id'],source_id=row['id'],
                strategy=model,status='open',entry_ms=book['observed_ms'],take=take,
                last_processed_ms=start,bars_held=0,partial_checked=False))
    for trade in doc['trades']:
        if trade['status']!='open' or trade['partial_checked']:
            continue
        start = trade['last_processed_ms']
        bars = market.get((trade['symbol'],'15m'),[])
        first = next((b for b in bars if b['t']==start),None)
        if first:
            trade['partial_checked']=True
            # The bar includes prices from before the book snapshot.
            if first['h']>=trade['stop'] or first['l']<=trade['take']:
                trade.update(status='unverifiable',reason='partial_entry_bar_touch')
        elif bars and bars[-1]['t']>start:
            trade.update(status='unverifiable',reason='missing_entry_bar')
    advance({'trades':[t for t in doc['trades'] if t['partial_checked']]},market)
    scores=summary(doc)
    main=scores.get(MODELS[12],{})
    decisions=dict(Counter(r['decision'] for r in doc['setups'].values()))
    report=dict(closed=main.get('closed',0),net_r=main.get('net_r',0),
        max_drawdown_r=main.get('max_closed_dd_r',0), decisions=decisions,
        unverifiable=sum(t['strategy']==MODELS[12] and t['status']=='unverifiable' for t in doc['trades']),
        ready_for_review=main.get('closed',0)>=15, by_exit=scores, updated_ms=now)
    save(root/'vwap_quote_log.json',doc)
    save(root/'vwap_quote_review.json',report)


def alerts(doc, notified, now):
    for row in doc['setups'].values():
        key='VWAP_QUOTE:'+row['id']
        if row['decision']!='ENTERED' or key in notified:
            continue
        if 0 <= now-row['book']['observed_ms'] <= 120000:
            yield key, (f"🧪 纸 入场 · {row['symbol']} 简短 · 15 分钟\n"
                        f"型号 入场 {row['entry']:.8g} · 止损 {row['stop']:.8g} · 止盈 {row['entry_take']:.8g}\n"
                        "该玻璃经验证价值 100 USDT。 1:1 计划，含佣金和滑点。不考虑资金。")
