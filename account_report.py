"""一条 Telegram 消息中的 BingX 帐户摘要（只读）。运行：workflow_dispatch with 入场 account_report=true.

隐私（存储库和日志是公开的）：帐户数据仅存在于进程内存中，并且仅发送到 Telegram。
日志中仅打印行“account_report：已发送”或“account_report：错误（<安全代码>）”。文件/状态未写入。"""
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
    """（权益，可用）来自答案 /user/balance。"""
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
    """[{'sym','side','qty','entry','mark','upnl','lev','liq'}] 未平仓头寸。"""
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
    """报告文本。trades — 已与信号匹配的平仓交易（portfolio.match）。"""
    lines = ['💼 BingX 账户（只读）', f"快照时间 {msk(now_ms)} (莫斯科时间)"]
    eq, av = bal if bal else (None, None)
    if eq is not None or av is not None:
        s = f"USDT-M 合约：权益 {fmt_usd(eq, False)}"
        if av is not None:
            s += f" · 可用 {fmt_usd(av, False)}"
        lines.append(s)
    else:
        lines.append('余额：不可用')
    upnl = [p['upnl'] for p in (positions or []) if p.get('upnl') is not None]
    if upnl:
        lines.append(f"未实现盈亏：{fmt_usd(sum(upnl))}")
    lines.append('')
    if positions:
        lines.append(f"📂 未平仓持仓（{len(positions)}）：")
        for p in positions[:max_rows]:
            s = f"• {p['sym']} {p['side']} · {p['qty']:g} 枚 · 入场 {fmt_px(p['entry'])}"
            if p.get('mark'):
                s += f" · 标记价 {fmt_px(p['mark'])}"
            if p.get('upnl') is not None:
                s += f" · uPnL {fmt_usd(p['upnl'])}"
            if p.get('lev'):
                s += f" · {p['lev']:g}×"
            if p.get('liq'):
                s += f" · 强平价 ≈ {fmt_px(p['liq'])}"
            lines.append(s)
        if len(positions) > max_rows:
            lines.append(f"… 另有 {len(positions) - max_rows} 个")
    elif positions is not None:
        lines.append('📂 暂无未平仓持仓')
    else:
        lines.append('📂 持仓：不可用')
    lines.append('')
    lo = now_ms - days * DAY_MS
    closed = sorted((t for t in (trades or []) if t.get('closed') and (t.get('exit_t') or 0) >= lo),
                    key=lambda t: t['exit_t'])
    if closed:
        lines.append(f"🧾 近 {days} 天已平仓交易（{len(closed)}）：")
        for t in closed[-max_rows:]:
            src = f"信号 {t['model']}" if t.get('model') else '手动'
            r = f" ({t['r']:+.2f}R)" if t.get('r') is not None else ''
            lines.append(f"• {t['sym']} {t['side']} · {msk(t['exit_t'])} 莫斯科时间 · {t['qty']:g} 枚 · "
                         f"{fmt_px(t['entry'])} → {fmt_px(t['exit']) if t.get('exit') else '—'} · {fmt_usd(t['pnl'])}{r} · {src}")
        if len(closed) > max_rows:
            lines.append(f"… 仅显示最近 {max_rows} 条（共 {len(closed)} 条）")
        wins = sum(1 for t in closed if t['pnl'] > 0)
        lines.append(f"近 {days} 天合计：{fmt_usd(sum(t['pnl'] for t in closed))} · 盈利 {wins} / {len(closed)}")
    elif trades is not None:
        lines.append(f"🧾 近 {days} 天无已平仓交易")
    else:
        lines.append('🧾 交易历史：不可用')
    bad = {k: v for k, v in (parts or {}).items() if v != 'ok'}
    if bad:
        lines.append('⚠️ 未获取：' + ', '.join(f'{k} ({v})' for k, v in sorted(bad.items())))
    lines.append('机器人不下单（仅读取）。')
    return '\n'.join(lines)


def load_sent():
    """已发送 信号 来自state.json（仅用于比较；不向外部输出）。"""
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
