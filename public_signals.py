"""Telegram-слой публичной версии: только выбранные модели, фильтры, размер позиции, дневной лимит.

ТОЛЬКО СИГНАЛЫ (полу-live). Модуль не содержит кода выставления ордеров и не использует ключи биржи.
Решения принимаются по уже зарегистрированным в бумажных журналах сигналам:
  1. модель должна быть в списке active_models (settings.json или ACTIVE_MODELS);
  2. режим BTC 4H (market_regime_v4 через market_regime_gate): шорт пропускается при TRANSITION / UNKNOWN,
     лонг — при TRANSITION / UNKNOWN / DOWNTREND (собственный бычий фильтр лонг-модели bull_long_regime остаётся);
  3. сигнал пропускается, если стоп ближе min_stop_pct % к цене сигнала;
  4. размер: риск$ = депозит * risk% ; объём = риск$ / (стоп% + издержки%);
  5. дневной стоп: если реализованный бумажный результат уже отправленных сигналов за
     текущие сутки (UTC) <= -daily_loss_limit_pct % депозита, новые сигналы не отправляются
     до следующих суток UTC (один раз приходит уведомление); плюс лимит max_signals_per_day.
Причины пропусков пишутся в public_signals_latest.json и в state.json (public_signals.skip_log).
"""
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

from market_regime_gate import _asof_4h

DAY_MS = 86_400_000
DEFAULTS = {
    'active_models': ['OI_PRICE_EXPANSION_PROXY_SHORT_1H', 'MTF_LAB_WEEKLY_FLIP_SHORT_1H',
                      'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'],
    'deposit_usd': 80.0,
    'risk_pct': 1.0,                 # максимум риска на сделку, % депозита
    'cost_pct': 0.2,
    'leverages_shown': [5],
    'max_leverage': 5,
    'min_capped_risk_fraction': 0.5,  # при ограничении плечом: если реальный риск < 50% плана — сигнал пропускается
    'min_stop_pct': 2.0,
    'block_btc_4h_regimes_short': ['TRANSITION', 'UNKNOWN'],
    'block_btc_4h_regimes_long': ['TRANSITION', 'UNKNOWN', 'DOWNTREND'],
    'daily_loss_limit_pct': 3.0,
    'max_signals_per_day': 4,
    # Адаптивные веса моделей (риск на сделку зависит от скользящих бумажных результатов).
    'weighting': {
        'enabled': True,
        'window_trades': 20,          # скользящее окно: последние N закрытых бумажных сделок модели
        'fallback_days': 14,          # если закрытых сделок меньше N — берутся сделки за последние D дней
        'min_trades': 10,             # меньше этого — риск по умолчанию (default_risk_pct)
        'priority_risk_pct': 1.0,     # лучшая модель по среднему R (n >= min_trades, avg R > 0)
        'positive_risk_pct': 0.75,    # прочие с avg R > 0
        'nonpositive_risk_pct': 0.5,  # avg R <= 0
        'pause_min_trades': 15,       # пауза, если n >= этого и PF < pause_pf
        'pause_pf': 0.8,
        'unpause_pf': 1.0,            # снятие паузы, когда скользящий PF >= этого
        'default_risk_pct': {'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H': 0.75},
        'default_risk_pct_other': 1.0,
        'weekly_summary': True,
    },
}
ENV_FLOAT = {'DEPOSIT_USD': 'deposit_usd', 'RISK_PCT': 'risk_pct', 'COST_PCT': 'cost_pct',
             'MIN_STOP_PCT': 'min_stop_pct', 'DAILY_LOSS_LIMIT_PCT': 'daily_loss_limit_pct'}


def load_settings(root=None):
    s = dict(DEFAULTS)
    s['weighting'] = dict(DEFAULTS['weighting'])
    path = Path(root or Path(__file__).resolve().parent) / 'settings.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        s.update({k: v for k, v in data.items() if k in DEFAULTS and k != 'weighting'})
        if isinstance(data.get('weighting'), dict):
            s['weighting'].update(data['weighting'])
    except (OSError, ValueError):
        pass
    s['weighting'] = dict(s['weighting'])
    if os.getenv('WEIGHTING_ENABLED', '').strip() in ('0', 'false', 'False'):
        s['weighting']['enabled'] = False
    for env, key in ENV_FLOAT.items():
        raw = os.getenv(env, '').strip()
        if raw:
            try:
                s[key] = float(raw)
            except ValueError:
                pass
    raw = os.getenv('MAX_SIGNALS_PER_DAY', '').strip()
    if raw.isdigit():
        s['max_signals_per_day'] = int(raw)
    raw = os.getenv('ACTIVE_MODELS', '').strip()
    if raw:
        s['active_models'] = [x.strip() for x in raw.split(',') if x.strip()]
    return s


def active_models(root=None):
    return frozenset(load_settings(root)['active_models'])


def contract_map(payload):
    """{'BTC': {'min_qty':..,'min_usdt':..,'qty_precision':..}} из ответа /quote/contracts."""
    out = {}
    data = payload.get('data') if isinstance(payload, dict) else None
    if isinstance(data, dict):
        data = data.get('contracts', data.get('list', []))
    for row in data or []:
        try:
            symbol = row['symbol']
            if not symbol.endswith('-USDT'):
                continue
            out[symbol[:-5]] = {
                'min_qty': float(row.get('tradeMinQuantity') or 0),
                'min_usdt': float(row.get('tradeMinUSDT') or 0),
                'qty_precision': int(row.get('quantityPrecision') or 0)}
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def fmt(x):
    return f'{x:.8g}'


def size_position(entry, stop, side, settings, contract=None):
    """Размер позиции. Возвращает dict; ключ 'skip' заполнен, если открывать нельзя."""
    if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in (entry, stop)):
        return {'skip': 'BAD_PRICES'}
    stop_frac = abs(stop - entry) / entry
    if (side == 'SHORT' and stop <= entry) or (side == 'LONG' and stop >= entry):
        return {'skip': 'STOP_ON_WRONG_SIDE'}
    deposit, risk_pct = float(settings['deposit_usd']), float(settings['risk_pct'])
    cost = float(settings['cost_pct']) / 100
    risk_usd = deposit * risk_pct / 100
    notional = risk_usd / (stop_frac + cost)
    needed_lev = notional / deposit
    max_notional = deposit * float(settings['max_leverage'])
    capped = notional > max_notional
    if capped:                      # позиция ограничена максимальным плечом (реальный риск станет меньше плана)
        notional = max_notional
    qty = notional / entry
    note = []
    if contract:
        prec = max(0, contract['qty_precision'])
        step = 10 ** -prec
        qty = math.floor(qty / step + 1e-9) * step
        notional = qty * entry
        min_notional = max(contract['min_qty'] * entry, contract['min_usdt'])
        if qty < contract['min_qty'] or notional < contract['min_usdt']:
            return {'skip': 'BELOW_BINGX_MIN', 'stop_pct': stop_frac * 100, 'risk_usd': risk_usd,
                    'notional': notional, 'min_notional': min_notional, 'min_qty': contract['min_qty']}
        note.append(f"Мин. ордер BingX: {contract['min_qty']:g} монет / ${contract['min_usdt']:g} — ОК")
    else:
        note.append('Мин. ордер BingX не проверен (нет данных контракта) — проверь в приложении')
        qty = float(f'{qty:.4g}')
        notional = qty * entry
    real_risk = notional * (stop_frac + cost)
    if capped and real_risk < float(settings.get('min_capped_risk_fraction', 0.5)) * risk_usd:
        return {'skip': 'NEEDS_OVER_MAX_LEVERAGE', 'notional': notional, 'needed_leverage': needed_lev,
                'stop_pct': stop_frac * 100, 'risk_usd': risk_usd}
    return {'skip': None, 'stop_pct': stop_frac * 100, 'risk_usd': risk_usd, 'real_risk_usd': real_risk,
            'real_risk_pct': real_risk / deposit * 100, 'capped': capped,
            'notional': notional, 'qty': qty, 'needed_leverage': needed_lev,
            'margins': {int(lv): notional / lv for lv in settings['leverages_shown']},
            'notes': note,
            'warn_leverage': [int(lv) for lv in settings['leverages_shown'] if notional / lv > deposit]}


def btc_regime(market, signal_close_ms):
    try:
        return _asof_4h(market, 'BTC', signal_close_ms).get('regime', 'UNKNOWN')
    except Exception:
        return 'UNKNOWN'


def format_message(row, sizing, regime, settings, priority=False):
    side = row['side'].upper()
    head = '🟢 ТОРГОВЫЙ СИГНАЛ — LONG' if side == 'LONG' else '🔴 ТОРГОВЫЙ СИГНАЛ — SHORT'
    base = row['symbol']
    stop, take, ref = row['stop'], row.get('take'), row['reference_close']
    sgn = '−' if side == 'LONG' else '+'
    rr = ''
    if take and abs(ref - stop) > 0:
        rr = f" · RR {abs(take - ref) / abs(ref - stop):.1f}"
    margins = ' · '.join(f"{lv}× ${m:.2f}" for lv, m in sizing['margins'].items())
    risk_pct = float(settings['risk_pct'])
    weight = f"вес {risk_pct:g}% риска" + (' · ⭐ приоритет' if priority else '')
    lines = [head,
             f"{base}-USDT · {row['frame']}",
             f"Вход ≈ {fmt(ref)} (открытие следующей свечи; рынком или лимиткой рядом)",
             f"Стоп: {fmt(stop)} ({sgn}{sizing['stop_pct']:.2f}% от входа)",
             (f"Тейк: {fmt(take)}{rr}" if take else 'Тейк: нет'),
             f"Размер: {sizing['qty']:g} {base} ≈ ${sizing['notional']:.2f}",
             f"Маржа {margins}",
             f"Риск: ${sizing['real_risk_usd']:.2f} ({sizing['real_risk_pct']:.2f}% от ${settings['deposit_usd']:g})"]
    if sizing.get('capped'):
        lines.append(f"⚠️ Позиция ограничена плечом {int(settings['max_leverage'])}× (по плану нужно "
                     f"{sizing['needed_leverage']:.1f}×): риск ${sizing['real_risk_usd']:.2f} вместо ${sizing['risk_usd']:.2f}")
    lines += [f"Модель: {row['strategy']} · {weight}", f"BTC 4H: {regime}"]
    lines += sizing['notes']
    lines.append('Бот ордера не ставит: решение и исполнение — за тобой. Стоп ставь сразу.')
    return '\n'.join(lines)


def _trade_index(paper, lab):
    idx = {}
    for source in (paper, lab):
        for t in (source or {}).get('trades', []):
            if isinstance(t, dict) and 'id' in t:
                idx[t['id']] = t
    return idx


WEEK_MS = 7 * DAY_MS


def _has_open_duplicate(entries, index, row, now):
    """True, если по той же монете и модели уже есть неЗакрытый бумажный сигнал (отправленный или только отслеживаемый)."""
    for book in entries:
        for sid, v in book.items():
            if sid == row['id'] or v.get('symbol') != row['symbol'] or v.get('strategy') != row['strategy']:
                continue
            if v.get('status') == 'closed':
                continue
            t = index.get(sid)
            if t is None:
                if now - v.get('ts', 0) < 48 * 3_600_000:   # в журнале нет — считаем открытым 48 ч
                    return True
            elif t.get('status') in ('pending', 'open'):
                return True
    return False


# ---------- бумажный учёт исходов и адаптивные веса ----------

def update_outcomes(book, index, now):
    """Заполняет исходы отслеживаемых сигналов из бумажного журнала (вход/стоп/тейк/таймаут считает сам журнал
    по правилам удержания каждой модели). Не вошедшие сделки (invalid) удаляются из учёта."""
    for sid in list(book):
        v = book[sid]
        if v.get('status') == 'closed':
            continue
        t = index.get(sid)
        if t is None:
            continue
        if t.get('status') == 'closed' and isinstance(t.get('net_r'), (int, float)):
            v['status'] = 'closed'
            v['r'] = float(t['net_r'])
            v['closed_ms'] = int(t['exit_ms']) if isinstance(t.get('exit_ms'), int) else now
        elif t.get('status') == 'invalid':
            del book[sid]


def realized_today(sent, now, default_risk):
    """(сумма R, результат в % депозита, число закрытых) по отправленным сигналам, закрытым в текущие сутки UTC."""
    day0 = now // DAY_MS * DAY_MS
    total_r, pct, closed = 0.0, 0.0, 0
    for v in sent.values():
        if v.get('status') == 'closed' and v.get('closed_ms', 0) >= day0:
            total_r += v['r']
            pct += v['r'] * float(v.get('risk_pct', default_risk))
            closed += 1
    return total_r, pct, closed


def rolling_stats(results, now, w):
    """results: [{'r':..,'closed_ms':..}]. Окно: последние window_trades закрытых сделок; если их меньше —
    сделки за последние fallback_days суток."""
    results = sorted(results, key=lambda x: x['closed_ms'])
    n_window = int(w['window_trades'])
    if len(results) >= n_window:
        chosen = results[-n_window:]
    else:
        chosen = [x for x in results if x['closed_ms'] >= now - int(w['fallback_days']) * DAY_MS]
    rs = [x['r'] for x in chosen]
    wins = sum(r for r in rs if r > 0)
    losses = -sum(r for r in rs if r < 0)
    n = len(rs)
    pf = None if n == 0 else (wins / losses if losses > 0 else (99.0 if wins > 0 else 0.0))
    return {'n': n, 'total_r': round(sum(rs), 3), 'avg_r': round(sum(rs) / n, 4) if n else None,
            'pf': round(pf, 3) if pf is not None else None,
            'wr_pct': round(100 * sum(1 for r in rs if r > 0) / n, 1) if n else None}


def default_risk(model, s):
    w = s['weighting']
    return min(float(w['default_risk_pct'].get(model, w['default_risk_pct_other'])), float(s['risk_pct']))


def compute_weights(models, results_by_model, prev, now, s):
    """Пересчёт весов (раз в сутки UTC). Возвращает {model: {...stats, risk_pct, paused, priority, status}}."""
    w = s['weighting']
    cap = float(s['risk_pct'])
    out = {}
    for m in models:
        st = rolling_stats(results_by_model.get(m, []), now, w)
        was_paused = bool((prev or {}).get(m, {}).get('paused'))
        paused = was_paused
        if st['n'] >= int(w['pause_min_trades']) and st['pf'] is not None and st['pf'] < float(w['pause_pf']):
            paused = True
        elif was_paused and (st['n'] == 0 or (st['pf'] is not None and st['pf'] >= float(w['unpause_pf']))):
            paused = False
        out[m] = dict(st, paused=paused, priority=False, risk_pct=default_risk(m, s), basis='default')
    ready = [m for m in models if out[m]['n'] >= int(w['min_trades']) and not out[m]['paused']]
    best = None
    pos = [m for m in ready if out[m]['avg_r'] > 0]
    if pos:
        best = max(pos, key=lambda m: (out[m]['avg_r'], out[m]['n']))
    for m in models:
        o = out[m]
        if o['paused']:
            o['risk_pct'] = 0.0; o['basis'] = 'paused'
        elif o['n'] >= int(w['min_trades']):
            if m == best:
                o['risk_pct'], o['priority'], o['basis'] = float(w['priority_risk_pct']), True, 'best_avg_r'
            elif o['avg_r'] > 0:
                o['risk_pct'], o['basis'] = float(w['positive_risk_pct']), 'avg_r_positive'
            else:
                o['risk_pct'], o['basis'] = float(w['nonpositive_risk_pct']), 'avg_r_nonpositive'
            o['risk_pct'] = min(o['risk_pct'], cap)
        o['status'] = 'пауза' if o['paused'] else ('приоритет' if o['priority'] else 'активна')
    return out


def model_weight(weights, model, s):
    """Вес модели из сохранённых; если пересчёта ещё не было — значения по умолчанию."""
    if not s['weighting'].get('enabled', True):
        return {'risk_pct': float(s['risk_pct']), 'paused': False, 'priority': False, 'avg_r': None, 'n': 0}
    o = (weights or {}).get('models', {}).get(model)
    if o:
        return dict(o, risk_pct=min(float(o.get('risk_pct', 0)), float(s['risk_pct'])))
    return {'risk_pct': default_risk(model, s), 'paused': False, 'priority': False, 'avg_r': None, 'n': 0}


def weekly_summary_text(weights):
    lines = ['📊 Недельная сводка (скользящее окно: последние сделки/14 дн.; бумажные результаты)']
    for m, o in sorted((weights or {}).get('models', {}).items()):
        if o['n']:
            lines.append(f"{m}: n={o['n']} · WR {o['wr_pct']:.0f}% · {o['total_r']:+.1f}R · PF {o['pf']:.2f} · "
                         f"риск {o['risk_pct']:g}% · {o['status']}")
        else:
            lines.append(f"{m}: n=0 (нет закрытых сделок) · риск {o['risk_pct']:g}% · {o['status']}")
    return '\n'.join(lines)


def _prune(book, now, keep_days=45, keep_closed_per_model=60):
    for sid in [k for k, v in book.items() if v.get('ts', 0) < now - keep_days * DAY_MS]:
        del book[sid]
    by_model = {}
    for sid, v in book.items():
        if v.get('status') == 'closed':
            by_model.setdefault(v.get('strategy'), []).append((v.get('closed_ms', 0), sid))
    for items in by_model.values():
        for _, sid in sorted(items)[:-keep_closed_per_model]:
            del book[sid]


def prepare(root, paper, lab, state, market, now, contracts_payload=None, settings=None):
    """Возвращает (notifications, report). notifications = [(key, text)] для telegram()."""
    s = settings or load_settings(root)
    s = dict(s, weighting=dict(DEFAULTS['weighting'], **s.get('weighting', {})))
    active = set(s['active_models'])
    ps = state.setdefault('public_signals', {})
    for k, d in (('sent', {}), ('virtual', {}), ('skip_log', []), ('seen_skips', {})):
        ps.setdefault(k, d)
    contracts = contract_map(contracts_payload) if contracts_payload else {}
    index = _trade_index(paper, lab)
    day0 = now // DAY_MS * DAY_MS
    day_dt = datetime.fromtimestamp(day0 / 1000, timezone.utc)
    day_key = day_dt.strftime('%Y-%m-%d')

    # 1) исходы всех отслеживаемых сигналов (отправленных и «виртуальных» моделей на паузе)
    update_outcomes(ps['sent'], index, now)
    update_outcomes(ps['virtual'], index, now)

    # 2) раз в сутки UTC (первый запуск после 00:00 UTC) — пересчёт весов
    sig = json.dumps([s['weighting'], s['risk_pct'], sorted(active)], sort_keys=True)
    old = ps.get('weights') or {}
    if s['weighting'].get('enabled', True) and (old.get('day') != day_key or old.get('settings_sig') != sig):
        results = {}
        for book in (ps['sent'], ps['virtual']):
            for v in book.values():
                if v.get('status') == 'closed':
                    results.setdefault(v.get('strategy'), []).append({'r': v['r'], 'closed_ms': v['closed_ms']})
        prev = (ps.get('weights') or {}).get('models')
        ps['weights'] = {'day': day_key, 'computed_ms': now, 'settings_sig': sig,
                         'models': compute_weights(sorted(active), results, prev, now, s)}
    weights = ps.get('weights')

    sent_today = [sid for sid, v in ps['sent'].items() if v.get('ts', 0) >= day0]
    day_r, day_pct, day_closed = realized_today(ps['sent'], now, s['risk_pct'])
    halted = day_pct <= -float(s['daily_loss_limit_pct'])
    notifications, skips = [], []

    def skip(row, reason):
        sid = row['id']
        if sid in ps['seen_skips']:
            return
        ps['seen_skips'][sid] = now
        entry = {'id': sid, 'strategy': row['strategy'], 'reason': reason, 'ts': now}
        ps['skip_log'].append(entry)
        skips.append(entry)
        print(f"PUBLIC SKIP {sid}: {reason}")

    candidates = []
    for source in (paper, lab):
        for t in (source or {}).get('trades', []):
            if (isinstance(t, dict) and t.get('strategy') in active and t.get('status') == 'pending'
                    and t.get('id') not in ps['sent'] and t.get('id') not in ps['virtual']
                    and now < t.get('earliest_entry_ms', 0)
                    and t.get('registered_at_ms', 0) >= now - 3 * 3_600_000):
                candidates.append(t)
    candidates.sort(key=lambda t: (t.get('registered_at_ms', 0), t['id']))

    # 3) статические фильтры (режим BTC, минимальный стоп)
    eligible = []
    for row in candidates:
        if row['id'] in ps['seen_skips']:
            continue
        if halted:
            skip(row, f'DAILY_LOSS_LIMIT_{day_pct:.1f}PCT'); continue
        step = {'15m': 900_000, '30m': 1_800_000, '1h': 3_600_000, '4h': 14_400_000}[row['frame']]
        regime = btc_regime(market, row['signal_open_ms'] + step)
        blocked = s['block_btc_4h_regimes_short' if row['side'].upper() == 'SHORT' else 'block_btc_4h_regimes_long']
        if regime in blocked:
            skip(row, f'BTC_4H_{regime}_{row["side"].upper()}'); continue
        stop_pct = abs(row['stop'] - row['reference_close']) / row['reference_close'] * 100
        if stop_pct < float(s['min_stop_pct']):
            skip(row, f"STOP_{stop_pct:.2f}PCT_BELOW_{s['min_stop_pct']:g}PCT"); continue
        eligible.append((row, regime))

    # 4) порядок отправки: приоритет, затем больший риск, затем лучший средний R, затем время регистрации
    def rank(item):
        o = model_weight(weights, item[0]['strategy'], s)
        return (not o.get('priority'), -float(o.get('risk_pct', 0)), -(o.get('avg_r') or 0.0),
                item[0].get('registered_at_ms', 0), item[0]['id'])
    eligible.sort(key=rank)

    n_today = len(sent_today)
    for row, regime in eligible:
        o = model_weight(weights, row['strategy'], s)
        if _has_open_duplicate((ps['sent'], ps['virtual']), index, row, now):
            skip(row, 'DUPLICATE_OPEN_TRADE_SAME_SYMBOL_MODEL'); continue
        if o.get('paused'):
            ps['virtual'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                        'risk_pct': 0.0, 'virtual': True}
            skip(row, 'MODEL_PAUSED_PAPER_TRACKED_ONLY'); continue
        if n_today >= int(s['max_signals_per_day']):
            skip(row, f"MAX_SIGNALS_PER_DAY_{s['max_signals_per_day']}"); continue
        risk = float(o.get('risk_pct', s['risk_pct']))
        rs = dict(s, risk_pct=risk)
        sizing = size_position(row['reference_close'], row['stop'], row['side'].upper(), rs,
                               contracts.get(row['symbol']))
        if sizing.get('skip'):
            skip(row, sizing['skip']); continue
        notifications.append(('PUBLIC_SIGNAL:' + row['id'],
                              format_message(row, sizing, regime, rs, priority=bool(o.get('priority')))))
        ps['sent'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                 'notional': round(sizing['notional'], 2), 'risk_pct': round(sizing['real_risk_pct'], 4)}
        n_today += 1
    halt_key = 'PUBLIC_HALT:' + day_key
    if halted and halt_key not in state.get('notified', {}):
        notifications.append((halt_key,
            f"⛔ Дневной лимит убытка: бумажный результат отправленных сигналов за сутки UTC "
            f"{day_r:+.2f}R ≈ {day_pct:+.1f}% депозита (лимит −{s['daily_loss_limit_pct']:g}%). "
            'Новые сигналы не отправляются до следующих суток (00:00 UTC = 03:00 МСК).'))
    cap_key = 'PUBLIC_CAP:' + day_key
    if n_today >= int(s['max_signals_per_day']) and cap_key not in state.get('notified', {}):
        notifications.append((cap_key,
            f"🧱 Дневной лимит сигналов: {n_today} из {int(s['max_signals_per_day'])} за сутки UTC. "
            'Новые сигналы не отправляются до следующих суток (00:00 UTC = 03:00 МСК).'))
    # 5) раз в неделю (первый запуск в понедельник UTC) — короткая сводка
    iso = day_dt.isocalendar()
    week_key = f'PUBLIC_WEEKLY:{iso[0]}-W{iso[1]:02d}'
    if (s['weighting'].get('weekly_summary', True) and s['weighting'].get('enabled', True) and day_dt.weekday() == 0
            and weights and week_key not in state.get('notified', {})):
        notifications.append((week_key, weekly_summary_text(weights)))
    # чистка
    cutoff = now - 3 * DAY_MS
    ps['seen_skips'] = {k: v for k, v in ps['seen_skips'].items() if v >= cutoff}
    _prune(ps['sent'], now); _prune(ps['virtual'], now)
    ps['skip_log'] = ps['skip_log'][-300:]
    report = {'generated_ms': now, 'active_models': sorted(active),
              'settings': {k: s[k] for k in DEFAULTS if k != 'active_models'},
              'weights': weights,
              'signals_this_run': len([n for n in notifications if n[0].startswith('PUBLIC_SIGNAL:')]),
              'signals_sent_today_utc': n_today, 'day_realized_r': round(day_r, 3),
              'day_closed_trades': day_closed, 'day_result_pct_of_deposit': round(day_pct, 2),
              'halted': halted, 'skips_this_run': skips, 'live_orders': False}
    try:
        dest = Path(root) / 'public_signals_latest.json'
        tmp = dest.with_suffix('.tmp')
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        tmp.replace(dest)
    except OSError:
        pass
    return notifications, report
