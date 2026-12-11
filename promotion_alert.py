"""Алерт «Кандидат на повышение» для PAPER-моделей (только уведомление в Telegram; ничего не продвигает и не меняет).

Критерии (settings.json -> promotion_alert, все настраиваются): закрытых бумажных сделок >= min_trades (20), PF > min_pf (1.3),
суммарный R > min_total_r (0) и суммарный R без ЛУЧШЕГО календарного дня UTC (по времени закрытия) > min_r_without_best_day (0).
Отправляется один раз на модель; повторно — только если модель потом перестала удовлетворять критериям и снова им удовлетворила.
Маркер в state: public_signals.promotion_alerted = {модель: {'active': bool, 'alerts': int, 'day': 'YYYY-MM-DD'}} — без данных счёта."""
from datetime import datetime, timezone

DEFAULT = {'enabled': True, 'min_trades': 20, 'min_pf': 1.3, 'min_total_r': 0.0, 'min_r_without_best_day': 0.0,
           'max_alerts_per_model': 5}


def _day(ms):
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime('%Y-%m-%d')


def model_stats(ps, paper_models=None, active_models=()):
    """-> {модель: {'n','wins','wr_pct','total_r','pf','best_day','best_day_r','r_without_best_day'}} по закрытым бумажным сделкам."""
    by = {}
    for v in (ps.get('paper') or {}).values():
        m = v.get('strategy')
        if not m or m in set(active_models or ()):
            continue
        if paper_models is not None and m not in paper_models:
            continue
        if v.get('status') != 'closed' or not isinstance(v.get('r'), (int, float)):
            continue
        by.setdefault(m, []).append((v.get('closed_ms') or v.get('ts') or 0, float(v['r'])))
    out = {}
    for m, rows in by.items():
        rs = [r for _, r in rows]
        win = sum(r for r in rs if r > 0)
        loss = -sum(r for r in rs if r < 0)
        days = {}
        for t, r in rows:
            days[_day(t)] = days.get(_day(t), 0.0) + r
        best = max(days, key=lambda d: days[d]) if days else None
        total = sum(rs)
        out[m] = {'n': len(rs), 'wins': sum(r > 0 for r in rs), 'wr_pct': 100.0 * sum(r > 0 for r in rs) / len(rs),
                  'total_r': total, 'pf': (win / loss) if loss > 0 else (float('inf') if win > 0 else None),
                  'best_day': best, 'best_day_r': days.get(best, 0.0) if best else 0.0,
                  'r_without_best_day': total - (days.get(best, 0.0) if best else 0.0)}
    return out


def qualifies(st, cfg):
    if not st or st['n'] < int(cfg.get('min_trades', 20)):
        return False
    pf = st['pf']
    if pf is None or pf <= float(cfg.get('min_pf', 1.3)):
        return False
    return st['total_r'] > float(cfg.get('min_total_r', 0.0)) and \
        st['r_without_best_day'] > float(cfg.get('min_r_without_best_day', 0.0))


def _pf(x):
    return '∞' if x == float('inf') else (f'{x:.2f}' if x is not None else '—')


def text(model, st):
    return (f"📈 Кандидат на повышение: {model} — {st['n']} сделок, винрейт {st['wr_pct']:.0f}%, {st['total_r']:+.1f} R, "
            f"PF {_pf(st['pf'])}, без лучшего дня {st['r_without_best_day']:+.1f} R.\n"
            "Это НЕ торговый сигнал. Перевод в живые только по твоему решению: автоматически ничего не меняется.")


def evaluate(ps, s, now_ms):
    """Обновляет маркеры в ps и возвращает [(key, text)] для Telegram. Ключ уведомления уникален для каждого срабатывания."""
    cfg = dict(DEFAULT, **(s.get('promotion_alert') or {}))
    if not cfg.get('enabled', True):
        return []
    marks = ps.setdefault('promotion_alerted', {})
    stats = model_stats(ps, set(s.get('paper_only_models') or []) or None, s.get('active_models') or [])
    notes = []
    for m in sorted(set(stats) | set(marks)):
        st = stats.get(m)
        ok = qualifies(st, cfg)
        mk = marks.setdefault(m, {'active': False, 'alerts': 0})
        if ok and not mk.get('active'):
            if int(mk.get('alerts', 0)) < int(cfg.get('max_alerts_per_model', 5)):
                mk['alerts'] = int(mk.get('alerts', 0)) + 1
                mk['day'] = _day(now_ms)
                mk['active'] = True
                notes.append((f"PUBLIC_PROMO_CANDIDATE:{m}:{mk['alerts']}", text(m, st)))
            else:
                mk['active'] = True
        elif not ok and mk.get('active'):
            mk['active'] = False                      # выпала из критериев — при повторном соответствии снова уведомим
    return notes
