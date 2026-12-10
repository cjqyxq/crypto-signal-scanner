"""Сводка по счёту BingX (READ-ONLY) одним сообщением в Telegram. Запуск: workflow_dispatch с входом account_report=true.

Приватность (репозиторий и логи публичные): данные счёта живут только в памяти процесса и уходят только в Telegram.
В лог печатается лишь строка «account_report: sent» либо «account_report: error (<безопасный код>)». Файлы/state не пишутся."""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import bingx_account
import portfolio

MSK = timezone(timedelta(hours=3))
DAY_MS = 86_400_000
ROOT = Path(__file__).resolve().parent


def _f(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def fmt_px(x):
    return f'{x:.6g}' if isinstance(x, (int, float)) else '—'


def fmt_usd(x, sign=True):
    if x is None:
        return '—'
    if sign:
        return f"{'+' if x >= 0 else '−'}${abs(x):.2f}"
    return f'${x:.2f}'


def msk(ms):
    return datetime.fromtimestamp(ms / 1000, MSK).strftime('%d.%m %H:%M')


def balance_info(data):
    """(equity, available) из ответа /user/balance."""
    d = data.get('balance') if isinstance(data, dict) and 'balance' in data else data
    if isinstance(d, list):
        d = next((x for x in d if str(x.get('asset', 'USDT')).upper() == 'USDT'), d[0] if d else None)
    if not isinstance(d, dict):
        return None, None
    eq = _f(d.get('equity'))
    if eq is None:
        b = _f(d.get('balance'))
        eq = b + (_f(d.get('unrealizedProfit')) or 0.0) if b is not None else None
    av = None
    for k in ('availableMargin', 'availableBalance', 'available'):
        if d.get(k) is not None:
            av = _f(d[k])
            break
    return eq, av


def positions_info(data):
    """[{'sym','side','qty','entry','mark','upnl','lev','liq'}] открытых позиций."""
    rows = data if isinstance(data, list) else ((data or {}).get('positions') or []) if isinstance(data, dict) else []
    out = []
    for p in rows:
        amt = _f(p.get('positionAmt')) or 0.0
        if abs(amt) <= 0:
            continue
        ps = str(p.get('positionSide') or '').upper()
        side = ps if ps in ('LONG', 'SHORT') else ('LONG' if amt > 0 else 'SHORT')
        entry = _f(p.get('avgPrice') if p.get('avgPrice') is not None else p.get('entryPrice'))
        liq = _f(p.get('liquidationPrice'))
        lev = _f(p.get('leverage'))
        out.append({'sym': portfolio.base_symbol(p.get('symbol')), 'side': side, 'qty': abs(amt), 'entry': entry,
                    'mark': _f(p.get('markPrice')), 'upnl': _f(p.get('unrealizedProfit')),
                    'lev': lev if lev else None, 'liq': liq if liq and liq > 0 else None})
    return out


def build_text(bal, positions, trades, now_ms, days=7, parts=None, max_rows=12):
    """Текст отчёта. trades — уже сопоставленные с сигналами закрытые сделки (portfolio.match)."""
    lines = ['💼 Счёт BingX (read-only)', f"Снято {msk(now_ms)} МСК"]
    eq, av = bal if bal else (None, None)
    if eq is not None or av is not None:
        s = f"USDT-M фьючерсы: эквити {fmt_usd(eq, False)}"
        if av is not None:
            s += f" · доступно {fmt_usd(av, False)}"
        lines.append(s)
    else:
        lines.append('Баланс: недоступен')
    upnl = [p['upnl'] for p in (positions or []) if p.get('upnl') is not None]
    if upnl:
        lines.append(f"Нереализованный PnL: {fmt_usd(sum(upnl))}")
    lines.append('')
    if positions:
        lines.append(f"📂 Открытые позиции ({len(positions)}):")
        for p in positions[:max_rows]:
            s = f"• {p['sym']} {p['side']} · {p['qty']:g} монет · вход {fmt_px(p['entry'])}"
            if p.get('mark'):
                s += f" · маркировка {fmt_px(p['mark'])}"
            if p.get('upnl') is not None:
                s += f" · uPnL {fmt_usd(p['upnl'])}"
            if p.get('lev'):
                s += f" · {p['lev']:g}×"
            if p.get('liq'):
                s += f" · ликвидация ≈ {fmt_px(p['liq'])}"
            lines.append(s)
        if len(positions) > max_rows:
            lines.append(f"… ещё {len(positions) - max_rows}")
    elif positions is not None:
        lines.append('📂 Открытых позиций нет')
    else:
        lines.append('📂 Позиции: недоступны')
    lines.append('')
    lo = now_ms - days * DAY_MS
    closed = sorted((t for t in (trades or []) if t.get('closed') and (t.get('exit_t') or 0) >= lo),
                    key=lambda t: t['exit_t'])
    if closed:
        lines.append(f"🧾 Закрытые сделки за {days} дн. ({len(closed)}):")
        for t in closed[-max_rows:]:
            src = f"сигнал {t['model']}" if t.get('model') else 'ручная'
            r = f" ({t['r']:+.2f}R)" if t.get('r') is not None else ''
            lines.append(f"• {t['sym']} {t['side']} · {msk(t['exit_t'])} МСК · {t['qty']:g} монет · "
                         f"{fmt_px(t['entry'])} → {fmt_px(t['exit']) if t.get('exit') else '—'} · {fmt_usd(t['pnl'])}{r} · {src}")
        if len(closed) > max_rows:
            lines.append(f"… показаны последние {max_rows} из {len(closed)}")
        wins = sum(1 for t in closed if t['pnl'] > 0)
        lines.append(f"Итог за {days} дн.: {fmt_usd(sum(t['pnl'] for t in closed))} · прибыльных {wins} из {len(closed)}")
    elif trades is not None:
        lines.append(f"🧾 Закрытых сделок за {days} дн. нет")
    else:
        lines.append('🧾 История сделок: недоступна')
    bad = {k: v for k, v in (parts or {}).items() if v != 'ok'}
    if bad:
        lines.append('⚠️ Не получено: ' + ', '.join(f'{k} ({v})' for k, v in sorted(bad.items())))
    lines.append('Бот ордера не ставит (только чтение).')
    return '\n'.join(lines)


def load_sent():
    """Отправленные сигналы из state.json (только для сопоставления; наружу не выводятся)."""
    try:
        st = json.loads((ROOT / 'state.json').read_text(encoding='utf-8'))
        return (st.get('public_signals') or {}).get('sent') or {}
    except Exception:
        return {}


def main():
    import public_signals
    s = public_signals.load_settings(ROOT)
    cfg = dict(s['account'], max_calls=60, portfolio_lookback_days=max(7, int(s['account'].get('portfolio_lookback_days', 7))))
    now_ms = int(time.time() * 1000)
    snap = bingx_account.snapshot(cfg, os.environ, now_ms, report_days=0)
    bal = balance_info(snap['balance_raw']) if snap.get('balance_raw') is not None else None
    positions = positions_info(snap['positions_raw']) if snap.get('positions_raw') is not None else None
    if not snap.get('ok'):
        print(f"account_report: error ({snap.get('reason') or 'unavailable'})")
        return 1
    trades = snap.get('trades')
    if trades is not None:
        acfg = s['account']
        try:
            trades = portfolio.match(trades, portfolio.signal_view(load_sent()),
                                     window_ms=int(float(acfg.get('match_window_hours', 2)) * 3_600_000),
                                     price_tol=float(acfg.get('match_price_tol_pct', 1.0)) / 100)
        except Exception:
            pass
    text = build_text(bal, positions, trades, now_ms, days=7, parts=snap.get('parts'))
    tok = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
    chat = os.environ.get('TELEGRAM_CHAT_ID', '').strip()
    if not tok or not chat:
        print('account_report: error (telegram_not_configured)')
        return 1
    import urllib.parse
    import urllib.request
    try:
        p = urllib.parse.urlencode({'chat_id': chat, 'text': text[:4000], 'disable_web_page_preview': 'true'}).encode()
        req = urllib.request.Request(f'https://api.telegram.org/bot{tok}/sendMessage', data=p, method='POST')
        with urllib.request.urlopen(req, timeout=20) as resp:
            ok = bool(json.loads(resp.read()).get('ok'))
    except Exception as e:
        print(f'account_report: error (telegram_{type(e).__name__})')
        return 1
    print('account_report: sent' if ok else 'account_report: error (telegram_not_ok)')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
