"""Telegram-слой публичной версии: только выбранные модели, фильтры, размер позиции, дневной лимит.

ТОЛЬКО PAPER. Модуль не содержит кода выставления ордеров и не использует ключи биржи.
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
    'risk_pct': 2.0,
    'cost_pct': 0.2,
    'leverages_shown': [5, 10],
    'max_leverage': 10,
    'min_stop_pct': 2.0,
    'block_btc_4h_regimes_short': ['TRANSITION', 'UNKNOWN'],
    'block_btc_4h_regimes_long': ['TRANSITION', 'UNKNOWN', 'DOWNTREND'],
    'daily_loss_limit_pct': 6.0,
    'max_signals_per_day': 3,
}
ENV_FLOAT = {'DEPOSIT_USD': 'deposit_usd', 'RISK_PCT': 'risk_pct', 'COST_PCT': 'cost_pct',
             'MIN_STOP_PCT': 'min_stop_pct', 'DAILY_LOSS_LIMIT_PCT': 'daily_loss_limit_pct'}


def load_settings(root=None):
    s = dict(DEFAULTS)
    path = Path(root or Path(__file__).resolve().parent) / 'settings.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        s.update({k: v for k, v in data.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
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
    needed_lev = notional / deposit
    if notional > deposit * float(settings['max_leverage']):
        return {'skip': 'NEEDS_OVER_MAX_LEVERAGE', 'notional': notional, 'needed_leverage': needed_lev,
                'stop_pct': stop_frac * 100, 'risk_usd': risk_usd}
    real_risk = notional * (stop_frac + cost)
    return {'skip': None, 'stop_pct': stop_frac * 100, 'risk_usd': risk_usd, 'real_risk_usd': real_risk,
            'notional': notional, 'qty': qty, 'needed_leverage': needed_lev,
            'margins': {int(lv): notional / lv for lv in settings['leverages_shown']},
            'notes': note,
            'warn_leverage': [int(lv) for lv in settings['leverages_shown'] if notional / lv > deposit]}


def btc_regime(market, signal_close_ms):
    try:
        return _asof_4h(market, 'BTC', signal_close_ms).get('regime', 'UNKNOWN')
    except Exception:
        return 'UNKNOWN'


def format_message(row, sizing, regime, settings):
    side = row['side'].upper()
    arrow = '🔻' if side == 'SHORT' else '🔺'
    base = row['symbol']
    stop, take, ref = row['stop'], row.get('take'), row['reference_close']
    margins = ' · '.join(f"{lv}× ${m:.2f}" for lv, m in sizing['margins'].items())
    lines = [f"{arrow} {side} {base}-USDT · {row['frame']}",
             f"Вход ≈ {fmt(ref)} (след. свеча) · Стоп {fmt(stop)} ({sizing['stop_pct']:.2f}%)"
             + (f" · Тейк {fmt(take)}" if take else ''),
             f"Объём ≈ ${sizing['notional']:.2f} = {sizing['qty']:g} {base} · маржа {margins}",
             f"Риск ${sizing['risk_usd']:.2f} ({settings['risk_pct']:g}% от ${settings['deposit_usd']:g}) · BTC 4H: {regime}",
             f"Модель: {row['strategy']}"]
    if sizing['warn_leverage']:
        lv = ', '.join(f'{x}×' for x in sizing['warn_leverage'])
        lines.append(f"⚠️ При {lv} маржи не хватает: нужно плечо ≥ {sizing['needed_leverage']:.1f}×")
    lines += sizing['notes']
    lines.append('PAPER-сигнал, ордера бот не ставит.')
    return '\n'.join(lines)


def _trade_index(paper, lab):
    idx = {}
    for source in (paper, lab):
        for t in (source or {}).get('trades', []):
            if isinstance(t, dict) and 'id' in t:
                idx[t['id']] = t
    return idx


def _has_open_duplicate(sent, index, row, now):
    """True, если по той же монете и модели уже отправленный сигнал ещё не закрыт в бумажном журнале."""
    for sid, v in sent.items():
        if sid == row['id'] or v.get('symbol') != row['symbol'] or v.get('strategy') != row['strategy']:
            continue
        t = index.get(sid)
        if t is None:
            if now - v.get('ts', 0) < 48 * 3_600_000:   # в журнале нет — считаем открытым 48 ч
                return True
        elif t.get('status') in ('pending', 'open'):
            return True
    return False


def realized_today_r(sent, index, now):
    day0 = now // DAY_MS * DAY_MS
    total, closed = 0.0, 0
    for sid in sent:
        t = index.get(sid)
        if (t and t.get('status') == 'closed' and isinstance(t.get('net_r'), (int, float))
                and isinstance(t.get('exit_ms'), int) and t['exit_ms'] >= day0):
            total += t['net_r']
            closed += 1
    return total, closed


def prepare(root, paper, lab, state, market, now, contracts_payload=None, settings=None):
    """Возвращает (notifications, report). notifications = [(key, text)] для telegram()."""
    s = settings or load_settings(root)
    active = set(s['active_models'])
    ps = state.setdefault('public_signals', {'sent': {}, 'skip_log': [], 'seen_skips': {}})
    ps.setdefault('sent', {}); ps.setdefault('skip_log', []); ps.setdefault('seen_skips', {})
    contracts = contract_map(contracts_payload) if contracts_payload else {}
    index = _trade_index(paper, lab)
    day0 = now // DAY_MS * DAY_MS
    day_key = datetime.fromtimestamp(day0 / 1000, timezone.utc).strftime('%Y-%m-%d')
    sent_today = [sid for sid, v in ps['sent'].items() if v.get('ts', 0) >= day0]
    day_r, day_closed = realized_today_r(ps['sent'], index, now)
    day_pct = day_r * float(s['risk_pct'])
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
                    and t.get('id') not in ps['sent'] and now < t.get('earliest_entry_ms', 0)
                    and t.get('registered_at_ms', 0) >= now - 3 * 3_600_000):
                candidates.append(t)
    candidates.sort(key=lambda t: (t.get('registered_at_ms', 0), t['id']))
    n_today = len(sent_today)
    for row in candidates:
        if row['id'] in ps['seen_skips']:
            continue
        if halted:
            skip(row, f'DAILY_LOSS_LIMIT_{day_pct:.1f}PCT'); continue
        if n_today >= int(s['max_signals_per_day']):
            skip(row, f"MAX_SIGNALS_PER_DAY_{s['max_signals_per_day']}"); continue
        step = {'15m': 900_000, '30m': 1_800_000, '1h': 3_600_000, '4h': 14_400_000}[row['frame']]
        regime = btc_regime(market, row['signal_open_ms'] + step)
        blocked = s['block_btc_4h_regimes_short' if row['side'].upper() == 'SHORT' else 'block_btc_4h_regimes_long']
        if regime in blocked:
            skip(row, f'BTC_4H_{regime}_{row["side"].upper()}'); continue
        if _has_open_duplicate(ps['sent'], index, row, now):
            skip(row, 'DUPLICATE_OPEN_TRADE_SAME_SYMBOL_MODEL'); continue
        stop_pct = abs(row['stop'] - row['reference_close']) / row['reference_close'] * 100
        if stop_pct < float(s['min_stop_pct']):
            skip(row, f"STOP_{stop_pct:.2f}PCT_BELOW_{s['min_stop_pct']:g}PCT"); continue
        sizing = size_position(row['reference_close'], row['stop'], row['side'].upper(), s,
                               contracts.get(row['symbol']))
        if sizing.get('skip'):
            skip(row, sizing['skip']); continue
        notifications.append(('PUBLIC_SIGNAL:' + row['id'], format_message(row, sizing, regime, s)))
        ps['sent'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                 'notional': round(sizing['notional'], 2)}
        n_today += 1
    halt_key = 'PUBLIC_HALT:' + day_key
    if halted and halt_key not in state.get('notified', {}):
        notifications.append((halt_key,
            f"⛔ Дневной лимит убытка: бумажный результат отправленных сигналов за сутки UTC "
            f"{day_r:+.2f}R ≈ {day_pct:+.1f}% депозита (лимит −{s['daily_loss_limit_pct']:g}%). "
            'Новые сигналы не отправляются до следующих суток (00:00 UTC = 03:00 МСК).'))
    # чистка
    cutoff = now - 3 * DAY_MS
    ps['seen_skips'] = {k: v for k, v in ps['seen_skips'].items() if v >= cutoff}
    ps['sent'] = {k: v for k, v in ps['sent'].items() if v.get('ts', 0) >= now - 14 * DAY_MS}
    ps['skip_log'] = ps['skip_log'][-300:]
    report = {'generated_ms': now, 'active_models': sorted(active),
              'settings': {k: s[k] for k in DEFAULTS if k != 'active_models'},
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
