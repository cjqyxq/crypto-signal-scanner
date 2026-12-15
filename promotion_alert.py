"""针对 PAPER 模型的“促销候选”警报（仅 Telegram 通知；不会促销或更改任何内容）。

标准（settings.json -> Promotion_alert，全部可配置）：已平仓纸质交易 >= min_trades (20)，PF > min_pf (1.3)，
总 R > min_total_r (0) 且不含最佳 UTC 日历日的总 R（按结束时间）> min_r_without_best_day (0)。
每个型号发送一次；再次 - 仅当模型不再满足标准并再次满足它们时。
状态标记：public_signals.promotion_alerted = {model: {'active': bool, 'alerts': int, 'day': 'YYYY-MM-DD'}} - 没有帐户数据。"""
from datetime import datetime, timezone

DEFAULT = {'enabled': True, 'min_trades': 20, 'min_pf': 1.3, 'min_total_r': 0.0, 'min_r_without_best_day': 0.0,
           'max_alerts_per_model': 5}


def _day(ms):
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime('%Y-%m-%d')


def model_stats(ps, paper_models=None, active_models=()):
    """-> {型号： {'n','wins','wr_pct','total_r','pf','best_day','best_day_r','r_without_best_day'}} 对于已关闭的纸质交易。"""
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
    return (f"📈 晋升候选：{model} — {st['n']} 笔交易、胜率 {st['wr_pct']:.0f}%, 累计 {st['total_r']:+.1f} R, "
            f"PF {_pf(st['pf'])}, 剔除最佳单日后 {st['r_without_best_day']:+.1f} R。\n"
            "这不是交易信号。切换为实盘仅由你决定：系统不会自动做任何更改。")


def evaluate(ps, s, now_ms):
    """更新 ps 中的令牌并为 Telegram 返回 [(key, text)]。每个触发器的通知键都是唯一的。"""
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
            mk['active'] = False                      # 不符合标准 - 如果您再次符合标准，我们将再次通知您
    return notes
