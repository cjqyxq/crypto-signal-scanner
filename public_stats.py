"""Статистика публичной версии: суточные файлы stats/daily/YYYY-MM-DD.json и скользящая сводка stats/summary.json.

Файлы пишутся при каждом запуске (перезаписываются), лежат в ветке `state`.
Счётчики отправленных / заблокированных сигналов копятся в state.json (public_signals.stats),
закрытые результаты считаются заново из учётных книг (sent / virtual / paper).
"""
import json
import re
from pathlib import Path

DAY_MS = 86_400_000


def reason_key(reason):
    """Нормализация причины пропуска для счётчиков (без чисел)."""
    if reason.startswith('STOP_') and '_BELOW_' in reason:
        return 'STOP_BELOW_MIN'
    if reason.startswith('ATR_'):
        return 'ATR_BELOW_MIN' if reason.endswith('BELOW_MIN') else 'ATR_ABOVE_MAX'
    return re.sub(r'_-?[\d.]+(PCT)?$', '', reason)


def bump(d, key, n=1):
    d[key] = d.get(key, 0) + n


def pf_stats(rs):
    n = len(rs)
    wins = sum(r for r in rs if r > 0)
    losses = -sum(r for r in rs if r < 0)
    pf = None if n == 0 else (wins / losses if losses > 0 else (99.0 if wins > 0 else 0.0))
    return {'n': n, 'total_r': round(sum(rs), 3), 'avg_r': round(sum(rs) / n, 4) if n else None,
            'pf': round(pf, 3) if pf is not None else None,
            'wr_pct': round(100 * sum(1 for r in rs if r > 0) / n, 1) if n else None}


WHATIF = (('EMA50 4H', 'f_ema50', 'PASS', 'FAIL'), ('EMA200 4H', 'f_ema200', 'PASS', 'FAIL'), ('RSI14 4H', 'f_rsi', 'PASS', 'FAIL'),
          ('Supertrend 4H', 'f_st', 'PASS', 'FAIL'), ('Funding', 'funding_pass', 'PASS', 'FAIL'),
          ('CVD 4ч', 'cvd4h_agree', 'AGREE', 'DISAGREE'), ('CVD 1ч', 'cvd1h_agree', 'AGREE', 'DISAGREE'),
          ('ATR', 'atr_flag', 'OK', None), ('Шок BTC', 'shock', 'NONE', None), ('Грейд A', 'grade', 'A', None))


def whatif(entries):
    """{фильтр: {'pass': stats, 'fail': stats}}. Для ATR/шока/грейда «не прошли» = любое другое значение флага (кроме отсутствующего)."""
    out = {}
    for name, key, good, bad in WHATIF:
        p_, f_ = [], []
        for v in entries:
            val = v.get(key)
            if val in (None, 'NA', 'FLAT'):
                continue
            if val == good:
                p_.append(v['r'])
            elif bad is None or val == bad:
                f_.append(v['r'])
        out[name] = {'pass': pf_stats(p_), 'fail': pf_stats(f_)}
    return out


def _group(entries, key):
    out = {}
    for v in entries:
        out.setdefault(v.get(key) or '—', []).append(v['r'])
    return {k: pf_stats(rs) for k, rs in sorted(out.items())}


def _closed(book, lo=None, hi=None):
    for v in book.values():
        if v.get('status') == 'closed' and isinstance(v.get('r'), (int, float)):
            ms = v.get('closed_ms', 0)
            if (lo is None or ms >= lo) and (hi is None or ms < hi):
                yield v


def build_daily(ps, day_key, day0):
    """Суточная статистика: счётчики + закрытые за сутки (UTC)."""
    c = (ps.get('stats', {}).get('days', {}) or {}).get(day_key, {})
    hi = day0 + DAY_MS
    live = list(_closed(ps.get('sent', {}), day0, hi))
    tracked = list(_closed(ps.get('virtual', {}), day0, hi))      # не отправлены: грейд C / пауза
    paper = list(_closed(ps.get('paper', {}), day0, hi))
    return {'date': day_key,
            'sent': {'total': c.get('sent', 0), 'by_model': c.get('sent_by_model', {}),
                     'by_grade': c.get('sent_by_grade', {})},
            'blocked_by_reason': c.get('blocked', {}),
            'not_sent_by_grade': c.get('not_sent_by_grade', {}),
            'closed_today': {
                'live_sent': {'total': pf_stats([v['r'] for v in live]),
                              'by_model': _group(live, 'strategy'), 'by_grade': _group(live, 'grade'),
                              'by_exit_reason': _group(live, 'exit_reason'),
                              'by_funding_pass': _group(live, 'funding_pass')},
                'tracked_not_sent': {'total': pf_stats([v['r'] for v in tracked]),
                                     'by_model': _group(tracked, 'strategy'), 'by_grade': _group(tracked, 'grade')},
                'paper_only': {'total': pf_stats([v['r'] for v in paper]), 'by_model': _group(paper, 'strategy'),
                               'by_exit_reason': _group(paper, 'exit_reason'),
                               'by_funding_pass': _group(paper, 'funding_pass')},
                'funding_all': _group(live + tracked + paper, 'funding_pass')}}


def build_summary(ps, now, weights=None, days=14):
    """Скользящая сводка по всем хранимым книгам (≈45 дней) + причины блокировок за последние `days` суток."""
    live = list(_closed(ps.get('sent', {})))
    tracked = list(_closed(ps.get('virtual', {})))
    paper = list(_closed(ps.get('paper', {})))
    blocked, sent_total, grade_counts = {}, 0, {}
    for key, c in (ps.get('stats', {}).get('days', {}) or {}).items():
        if key >= _day_key(now - days * DAY_MS):
            for r, n in c.get('blocked', {}).items():
                bump(blocked, r, n)
            sent_total += c.get('sent', 0)
            for g, n in c.get('sent_by_grade', {}).items():
                bump(grade_counts, g, n)
    paper_models = {}
    for v in paper:
        paper_models.setdefault(v.get('strategy'), []).append(v)
    return {'generated_ms': now,
            'live_sent': {'total': pf_stats([v['r'] for v in live]), 'by_model': _group(live, 'strategy'),
                          'by_grade': _group(live, 'grade'), 'by_exit_reason': _group(live, 'exit_reason'),
                          'by_cvd_agree': _group(live, 'cvd_agree'), 'by_cvd_div': _group(live, 'cvd_div'),
                          'by_funding_pass': _group(live, 'funding_pass')},
            'tracked_not_sent': {'total': pf_stats([v['r'] for v in tracked]), 'by_grade': _group(tracked, 'grade'),
                                 'by_cvd_agree': _group(tracked, 'cvd_agree'), 'by_model': _group(tracked, 'strategy')},
            'paper_only': {m: {'all': pf_stats([x['r'] for x in vs]),
                               'by_regime': _group(vs, 'regime'),
                               'by_btc_shock': _group(vs, 'shock'), 'by_cvd_agree': _group(vs, 'cvd_agree'),
                               'by_cvd_div': _group(vs, 'cvd_div'), 'by_funding_pass': _group(vs, 'funding_pass'), 'by_atr_flag': _group(vs, 'atr_flag'),
                               'by_exit_reason': _group(vs, 'exit_reason')} for m, vs in sorted(paper_models.items())},
            'funding_all': _group(live + tracked + paper, 'funding_pass'),
            'cvd_scales': {'cvd4h_agree': _group(live + tracked + paper, 'cvd4h_agree'),
                           'cvd1h_agree': _group(live + tracked + paper, 'cvd1h_agree')},
            'whatif': whatif(live + tracked + paper),
            f'last_{days}d': {'sent': sent_total, 'sent_by_grade': grade_counts, 'blocked_by_reason': blocked},
            'weights': (weights or {}).get('models')}


def _day_key(ms):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%d')


def write_stats(root, day_key, daily, summary, keep_days=90):
    """stats/daily/<day>.json и stats/summary.json. Ошибки записи не должны валить сканер."""
    try:
        base = Path(root) / 'stats'
        (base / 'daily').mkdir(parents=True, exist_ok=True)
        (base / 'daily' / f'{day_key}.json').write_text(json.dumps(daily, ensure_ascii=False, indent=2) + '\n',
                                                       encoding='utf-8')
        (base / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n',
                                           encoding='utf-8')
        files = sorted((base / 'daily').glob('*.json'))
        for f in files[:-int(keep_days)]:
            f.unlink()
        return True
    except OSError:
        return False


def daily_text(daily):
    s = daily['sent']
    grades = ' '.join(f'{g}:{n}' for g, n in sorted(s['by_grade'].items())) or '—'
    blocked = ', '.join(f'{k}×{n}' for k, n in sorted(daily['blocked_by_reason'].items(), key=lambda kv: -kv[1])[:5]) or '—'
    lv = daily['closed_today']['live_sent']['total']
    pp = daily['closed_today']['paper_only']['total']
    return (f"📅 Итоги {daily['date']} (UTC): отправлено {s['total']} (грейды {grades}); "
            f"не отправлено по грейду: {sum(daily['not_sent_by_grade'].values())}; блокировки: {blocked}. "
            f"Закрыто live: n={lv['n']}, {lv['total_r']:+.2f}R; paper-only: n={pp['n']}, {pp['total_r']:+.2f}R.")
