"""BingX Portfolio（只读）：根据执行重建交易，链接到发送的交易 信号，电报文本。

隐私（公共存储库）：每次启动时，所有内容都会根据 API 响应在内存中计算；状态/日志中没有这些
没有写。唯一的例外是一次性通知的已关闭交易的“已看到”列表：这是固定长度的
不透明 HMAC-SHA256 列表（BINGX_SECRET_KEY，交易标识符），没有时间、符号和金额，辅以随机的
值最多为恒定长度（长度不表示交易数量）。如果没有密钥，就不可能使用这样的哈希来选择交易。"""
import hashlib
import hmac
import os
from math import isfinite

MIN = 60_000
HOUR = 3_600_000
SEEN_LEN = 64


def _f(x, default=0.0):
    try:
        v = float(x)
        return v if isfinite(v) else default
    except (TypeError, ValueError):
        return default


def base_symbol(sym):
    return str(sym or '').upper().replace('-USDT', '').replace('USDT', '')


def norm_fill(x):
    """使 BingX 执行具有统一的外观；如果缺少必填字段，则无。"""
    sym = base_symbol(x.get('symbol'))
    price, qty = _f(x.get('price')), abs(_f(x.get('qty') if x.get('qty') is not None else x.get('volume')))
    t = int(_f(x.get('time') if x.get('time') is not None else x.get('filledTm'), 0))
    side = str(x.get('side') or '').upper()
    if not sym or price <= 0 or qty <= 0 or t <= 0 or side not in ('BUY', 'SELL'):
        return None
    ps = str(x.get('positionSide') or '').upper()
    return {'sym': sym, 'side': side, 'pos_side': ps if ps in ('LONG', 'SHORT') else 'NET', 'price': price, 'qty': qty,
            't': t, 'pnl': _f(x.get('realizedPnl')), 'fee': _f(x.get('fee') if x.get('fee') is not None else x.get('commission')),
            'oid': str(x.get('orderId') or ''), 'tid': str(x.get('tradeId') or '')}


def build_trades(fills):
    """执行->交易。交易 = 从零持仓到归零（按交易品种和持仓方）。
    {'sym','side','entry_t','entry','qty','notional','exit_t','exit','pnl','closed','fills'};盈亏 = 实现盈亏 + 佣金。"""
    rows = sorted((n for n in (norm_fill(x) for x in fills or []) if n), key=lambda n: (n['t'], n['tid'], n['oid']))
    books, out = {}, []
    for f in rows:
        key = (f['sym'], f['pos_side'])
        b = books.get(key)
        if f['pos_side'] == 'NET':
            signed = f['qty'] if f['side'] == 'BUY' else -f['qty']
        else:                                   # 对冲模式：买入开多，卖出开空（反之则平仓）
            opening = (f['side'] == 'BUY') == (f['pos_side'] == 'LONG')
            signed = f['qty'] if opening else -f['qty']
            signed = signed if f['pos_side'] == 'LONG' else -signed
        if b is None:
            b = books[key] = {'pos': 0.0, 'tr': None}
        remaining = signed
        touched = None
        while abs(remaining) > 1e-12:
            tr = b['tr']
            if tr is None:
                if touched is None and abs(f['pnl']) > 0:           # 平掉开仓位于历史窗口之外的仓位 - 跳过
                    break
                side = 'LONG' if remaining > 0 else 'SHORT'
                tr = b['tr'] = {'sym': f['sym'], 'side': side, 'entry_t': f['t'], 'open_qty': 0.0, 'open_cost': 0.0,
                                'max_qty': 0.0, 'close_qty': 0.0, 'close_cost': 0.0, 'exit_t': None, 'pnl': 0.0,
                                'closed': False, 'fills': 0}
                b['pos'] = 0.0
            if touched is None:
                touched = tr
            same = (remaining > 0) == (tr['side'] == 'LONG')
            if same:
                q = abs(remaining)
                tr['open_qty'] += q; tr['open_cost'] += q * f['price']; b['pos'] += q if tr['side'] == 'LONG' else -q
                tr['max_qty'] = max(tr['max_qty'], abs(b['pos']))
                remaining = 0.0
            else:
                q = min(abs(remaining), abs(b['pos']))
                tr['close_qty'] += q; tr['close_cost'] += q * f['price']
                b['pos'] += -q if tr['side'] == 'LONG' else q
                remaining += q if remaining < 0 else -q
                tr['exit_t'] = f['t']
                if abs(b['pos']) < 1e-12:
                    tr['closed'] = True
                    out.append(b['tr']); b['tr'] = None
            tr['fills'] += 1
        if touched is not None:                  # 损益和执行费用与其首先受影响的交易相关
            touched['pnl'] += f['pnl'] + f['fee']
            touched['last_oid'] = f['oid'] or f['tid']
    for b in books.values():
        if b['tr'] is not None:
            out.append(b['tr'])
    res = []
    for tr in out:
        entry = tr['open_cost'] / tr['open_qty'] if tr['open_qty'] else None
        if not entry:
            continue
        res.append({'sym': tr['sym'], 'side': tr['side'], 'entry_t': tr['entry_t'], 'entry': entry, 'qty': tr['max_qty'],
                    'notional': entry * tr['max_qty'], 'exit_t': tr['exit_t'] if tr['closed'] else None,
                    'exit': (tr['close_cost'] / tr['close_qty']) if tr['closed'] and tr['close_qty'] else None,
                    'pnl': tr['pnl'], 'closed': tr['closed'], 'oid': tr.get('last_oid', '')})
    return sorted(res, key=lambda r: r['entry_t'])


def signal_view(sent):
    """来自 ps['sent'] - 仅那些发送的 信号，这已经保存了边/入场/止损."""
    out = []
    for sid, v in (sent or {}).items():
        if v.get('side') and v.get('entry') and v.get('stop') and v.get('ts'):
            out.append({'id': sid, 'sym': base_symbol(v.get('symbol')), 'side': str(v['side']).upper(),
                        'entry': float(v['entry']), 'stop': float(v['stop']), 't': int(v['ts']),
                        'model': v.get('strategy')})
    return out


def match(trades, signals, window_ms=2 * HOUR, price_tol=0.01, lead_ms=2 * MIN):
    """交易 <-> 信号：相同的符号和边， 入场 之后 信号 不晚于window_ms，价格 入场 在 Price_tol 范围内。
    大家 信号 每笔交易都使用一次（时间最接近的交易对首先使用）。剩下的就是“手动”了。"""
    pairs = []
    for i, tr in enumerate(trades):
        for j, sg in enumerate(signals):
            if tr['sym'] != sg['sym'] or tr['side'] != sg['side']:
                continue
            dt = tr['entry_t'] - sg['t']
            if -lead_ms <= dt <= window_ms and abs(tr['entry'] / sg['entry'] - 1) <= price_tol:
                pairs.append((abs(dt), i, j))
    used_t, used_s, res = set(), set(), {}
    for _, i, j in sorted(pairs):
        if i in used_t or j in used_s:
            continue
        used_t.add(i); used_s.add(j)
        res[i] = signals[j]
    out = []
    for i, tr in enumerate(trades):
        z = dict(tr, model=None, signal_id=None, r=None)
        sg = res.get(i)
        if sg:
            z['model'], z['signal_id'] = sg['model'], sg['id']
            risk = abs(tr['entry'] - sg['stop'])
            if tr['closed'] and tr['exit'] and risk > 0:
                z['r'] = (1 if tr['side'] == 'LONG' else -1) * (tr['exit'] - tr['entry']) / risk
        out.append(z)
    return out


def trade_hid(secret, tr):
    msg = f"{tr['sym']}|{tr['side']}|{tr['entry_t']}|{tr.get('exit_t')}|{tr.get('oid')}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()[:20]


def _fresh_seen():
    return [os.urandom(10).hex() for _ in range(SEEN_LEN)]


def new_closures(trades, seen, now_ms, window_ms=3 * HOUR):
    """交易在最后一个 window_ms 内关闭，其哈希值尚未出现在 saw ->（交易列表，更新后的 see）中。
    首次启动（显示为空）：所有已关闭的内容都被视为可见 - 没有关于过去的通知。"""
    first = not seen
    seen = list(seen) if seen else _fresh_seen()
    known = set(seen)
    fresh = []
    for tr in trades:
        if not tr['closed'] or not tr.get('hid') or tr['hid'] in known:
            continue
        if not first and now_ms - (tr['exit_t'] or 0) <= window_ms:
            fresh.append(tr)
        seen.insert(0, tr['hid']); known.add(tr['hid'])
    return fresh, seen[:SEEN_LEN]


# ---------- 文本（仅限电报） ----------

def _usd(x):
    return f"{'+' if x >= 0 else '−'}${abs(x):.2f}"


def _px(x):
    return f"{x:.6g}"


def close_text(tr):
    src = f"信号 {tr['model']}" if tr.get('model') else '手动'
    r = f" ({tr['r']:+.2f}R)" if tr.get('r') is not None else ''
    return (f"📕 已平仓：{tr['sym']} {tr['side']} · {src} · {_usd(tr['pnl'])}{r} · "
            f"入场 {_px(tr['entry'])} → 出场 {_px(tr['exit'])}")


def per_model(trades):
    g = {}
    for tr in trades:
        if not tr['closed']:
            continue
        k = tr.get('model') or '手动'
        a = g.setdefault(k, {'n': 0, 'usd': 0.0, 'r': 0.0, 'nr': 0})
        a['n'] += 1; a['usd'] += tr['pnl']
        if tr.get('r') is not None:
            a['r'] += tr['r']; a['nr'] += 1
    return g


def section(positions, trades, now_ms, max_rows=8):
    """日报中的「持仓组合」部分：持仓 + 24 小时内已平仓 + 各模型实盘结果。"""
    lines = ['💼 持仓组合']
    open_tr = {(t['sym'], t['side']): t for t in trades if not t['closed']}
    if positions:
        lines.append(f"未平仓 ({len(positions)}):")
        for p in positions[:max_rows]:
            tr = open_tr.get((p['sym'], p['side']))
            src = f" · {tr['model']}" if tr and tr.get('model') else (' · 手动' if tr else '')
            lines.append(f"• {p['sym']} {p['side']} 入场 {_px(p['entry'])} · 名义 ${p['notional']:.2f} · uPnL {_usd(p['upnl'])}{src}")
        if len(positions) > max_rows:
            lines.append(f"… 另有 {len(positions) - max_rows} 个")
    elif positions is not None:
        lines.append('未平仓: 无')
    day = [t for t in trades if t['closed'] and now_ms - (t['exit_t'] or 0) <= 24 * HOUR]
    if day:
        lines.append(f"近 24 小时已平仓 ({len(day)}):")
        for t in day[-max_rows:]:
            src = f"信号 {t['model']}" if t.get('model') else '手动'
            r = f" ({t['r']:+.2f}R)" if t.get('r') is not None else ''
            lines.append(f"• {t['sym']} {t['side']} · {src} · {_usd(t['pnl'])}{r}")
    else:
        lines.append('近 24 小时已平仓: 无')
    pm = per_model(trades)
    if pm:
        lines.append('各模型实盘结果： ' + ' · '.join(
            f"{k} n={a['n']}, {_usd(a['usd'])}" + (f", {a['r']:+.1f}R" if a['nr'] else '')
            for k, a in sorted(pm.items(), key=lambda kv: -kv[1]['n'])[:5]))
    return '\n'.join(lines)
