"""监控 BingX 未平仓头寸（只读：仅获取；不放置、移动或平仓任何东西）。

每次启动：对于每个未平仓头寸，它都会检查条件并仅发送到 Telegram（“PRIVATE:...”键未写入状态）：
  1. no_stop - 否 止损 订单（STOP*类型的条件订单）；
  2. lev      — 杠杆 高于 max_leverage（默认 10×）；
  3. plus_1r - 价格达到+1R（R = 距离 相对入场价 最多 止损)→“关闭50%并转让 止损 达到收支平衡”；
  4.near_liq - 价格更接近liq_proximity（30%）距离“入场 → 强平» 定价强平;
5. 金字塔 - 位置 ≥ +1R 且 止损 达到盈亏平衡或进一步→“可以添加”，调整大小以使总风险≤原始风险（1倍）；
  6. Trail - after +1R：尾随-止损 “最优价格∓N×ATR”改善了当前 止损 by ≥alert_step_r·R（以步骤为单位，与祖父）。
只是一些建议：机器人不会放置任何东西。 5-6 的 R 取自 止损 信号 机器人（传输后 止损在 保本 原始 R 手动
位置未知——那么就不会出现提示5；对于 6，使用尚未传输的一个 止损-订单）。
隐私（存储库和国家分支机构是公开的）：符号、金额、价格、仓位 ID - 仅在 Telegram 文本中。仅限州内商店
用于重复数据删除的不透明 HMAC-SHA256（BINGX_SECRET_KEY，位置|条件）的恒定长度列表（添加随机值，
作为投资组合的查看列表）和每日警报计数器。在日志中 - 仅“positions_checked=Nalerts=M”。"""
import hashlib
import hmac
import os
import time
from datetime import datetime, timezone
from math import isfinite

DEFAULT = {'enabled': True, 'alert_no_stop': True, 'max_leverage': 10.0, 'r_multiple': 1.0, 'liq_proximity': 0.3,
           'max_alerts_per_day': 6, 'min_age_min': 3, 'price_timeout_calls': 8,
           'pyramid_hint': True, 'max_add_fraction': 1.0, 'trail_hint': True, 'trail_frame': '1h', 'kline_calls': 4}
TRAIL = {'atr_mult': 2.0, 'atr_period': 14, 'alert_step_r': 0.5}
KLINES_URL = 'https://open-api.bingx.com/openApi/swap/v3/quote/klines'
FRAME_MS = {'15m': 900_000, '1h': 3_600_000, '4h': 14_400_000}
SEEN_LEN = 64
PRICE_URL = 'https://open-api.bingx.com/openApi/swap/v2/quote/price'
STOP_TYPES = frozenset({'STOP_MARKET', 'STOP', 'TRAILING_STOP_MARKET', 'TRAILING_TP_SL', 'TRIGGER_MARKET', 'TRIGGER_LIMIT'})


def _f(x, d=0.0):
    try:
        v = float(x)
        return v if isfinite(v) else d
    except (TypeError, ValueError):
        return d


def _hid(secret, pos, cond):
    ident = pos.get('pid') or f"{pos['opened'] or ''}" or datetime.now(timezone.utc).strftime('%Y-%m-%d')
    msg = f"{pos['sym']}|{pos['side']}|{ident}|{cond}"
    return hmac.new((secret or 'no-secret').encode(), msg.encode(), hashlib.sha256).hexdigest()[:20]


def _fresh_seen():
    return [os.urandom(10).hex() for _ in range(SEEN_LEN)]


def stop_for(pos, orders):
    """->（价格 止损 失败的一方|无，是否有止损单：真/假/无）。 None = 订单不可用（我们不知道）。"""
    if orders is None:
        return None, None
    stops = [o for o in orders if o['sym'] == pos['sym'] and o['type'] in STOP_TYPES and o['pos_side'] in (None, pos['side'])]
    if not stops:
        return None, False
    entry = pos['entry']
    adverse = [o['stop'] for o in stops if o.get('stop') and (o['stop'] < entry if pos['side'] == 'LONG' else o['stop'] > entry)]
    if adverse:
        return min(adverse, key=lambda p: abs(p - entry)), True
    return None, True                                # 止损 是的，但在盈亏平衡/利润或尾随 - R 未定义


def signal_stop(pos, sent, now, tol=0.01, max_age_ms=72 * 3_600_000, include_closed=False):
    """如果位置是这样的 信号 机器人（符号/侧面/入场 ±tol），拿走它 止损 作为 R 的备用来源。"""
    best = None
    for v in (sent or {}).values():
        if (v.get('status') == 'closed' and not include_closed) or not v.get('stop') or not v.get('entry'):
            continue
        if str(v.get('symbol', '')).upper().replace('-USDT', '') != pos['sym'] or str(v.get('side', '')).upper() != pos['side']:
            continue
        if now - int(v.get('ts', 0)) > max_age_ms or abs(pos['entry'] / float(v['entry']) - 1) > tol:
            continue
        if best is None or v['ts'] > best['ts']:
            best = v
    return float(best['stop']) if best else None


def be_stop(pos, orders):
    """止损- 盈亏平衡或盈利订单（多头：≥ 入场, SHORT: ≤ 入场) — 最好（更接近价格）或无。"""
    if not orders:
        return None
    side, entry = pos['side'], pos['entry']
    st = [o['stop'] for o in orders if o['sym'] == pos['sym'] and o['type'] in STOP_TYPES and o['pos_side'] in (None, side)
          and o.get('stop') and ((o['stop'] >= entry) if side == 'LONG' else (o['stop'] <= entry))]
    if not st:
        return None
    return max(st) if side == 'LONG' else min(st)


def pyramid_add(pos, price, r, stop):
    """按价格price可以添加多少个币，这样总共 止损 全仓止损≤初始风险数量×R。
    qty_add ≤ qty × (R + side×(止损 − 入场)) / (side×(价格 − 止损))。不考虑佣金 (≈)。"""
    sd = 1 if pos['side'] == 'LONG' else -1
    qty, entry = abs(_f(pos.get('qty'))), pos['entry']
    gap = sd * (price - stop)
    if qty <= 0 or r <= 0 or gap <= 0:
        return 0.0
    return max(qty * (r + sd * (stop - entry)) / gap, 0.0)


def pyramid_hint(pos, price, r, stop, cfg):
    """(cond, text) 或 None：位置 ≥ +1R 且 止损在 保本/next → 关于添加的提示（每个位置一次）。"""
    if not (cfg.get('pyramid_hint', True) and price and r and r > 0 and stop):
        return None
    sd = 1 if pos['side'] == 'LONG' else -1
    entry = pos['entry']
    if sd * (price - entry) < r or sd * (stop - entry) < 0:
        return None
    qty = abs(_f(pos.get('qty')))
    add = min(pyramid_add(pos, price, r, stop), qty * float(cfg.get('max_add_fraction', 1.0)))
    if add <= 0:
        return None
    same = add >= qty * 0.999
    return ('pyramid', f"➕ {pos['sym']}-USDT {pos['side']}：仓位 ≥ +1R，止损已在保本（{stop:g}）。"
                       + ("可加仓相同规模" if same else "可加仓")
                       + f"，总风险不超过初始风险：最多 {add:.6g} 枚（约 ${add * price:.2f}）@ ≈{price:g}, "
                         f"统一止损 {stop:g}。仅供参考——机器人不会下任何单。")


def atr(bars, period=14):
    prev, a, trs = None, None, []
    for b in bars:
        tr = b['h'] - b['l'] if prev is None else max(b['h'] - b['l'], abs(b['h'] - prev), abs(b['l'] - prev))
        prev = b['c']
        if a is None:
            trs.append(tr)
            if len(trs) >= period:
                a = sum(trs[-period:]) / period
        else:
            a = (a * (period - 1) + tr) / period
    return a


def trail_hint(pos, bars, r, cur_stop, tcfg, frame='1h'):
    """（条件、文本）或无。 +1R后（以开业以来的最佳价格）：trail = best ∓ atr_mult×ATR，不更差 保本 (入场);
    提示线索是否比当前的更好 止损 通过≥alert_step_r·R。 cond 包含步骤号（一步一步）。"""
    tcfg = dict(TRAIL, **(tcfg or {}))
    if not (bars and r and r > 0 and cur_stop):
        return None
    sd = 1 if pos['side'] == 'LONG' else -1
    entry = pos['entry']
    a = atr(bars, int(tcfg['atr_period']))
    since = [b for b in bars if not pos.get('opened') or b['t'] + FRAME_MS.get(frame, 3_600_000) > pos['opened']]
    if not a or not since:
        return None
    best = max(b['h'] for b in since) if sd == 1 else min(b['l'] for b in since)
    if sd * (best - entry) < r:
        return None
    lvl = best - sd * float(tcfg['atr_mult']) * a
    lvl = max(lvl, entry) if sd == 1 else min(lvl, entry)
    step = float(tcfg.get('alert_step_r', 0.5)) * r
    if sd * (lvl - cur_stop) < step:
        return None
    k = int(sd * (lvl - entry) // step)
    return (f'trail:{k}', f"📈 {pos['sym']}-USDT {pos['side']}: 移动止损可上移至 {lvl:g} "
                          f"（最佳价格 {best:g} {'−' if sd == 1 else '+'} {float(tcfg['atr_mult']):g}×ATR({frame}) {a:.6g}）; "
                          f"当前止损 {cur_stop:g}。仅供参考——机器人不会移动任何东西。")


def fetch_klines(fetch, pos, frame, now_ms, limit=100):
    try:
        sym = pos.get('raw_symbol') or f"{pos['sym']}-USDT"
        doc = fetch(KLINES_URL, {'symbol': sym, 'interval': frame, 'limit': limit})
        step = FRAME_MS.get(frame, 3_600_000)
        out = []
        for x in (doc or {}).get('data') or []:
            try:
                b = {'t': int(x['time']), 'o': float(x['open']), 'h': float(x['high']), 'l': float(x['low']), 'c': float(x['close'])}
            except (KeyError, TypeError, ValueError):
                continue
            if b['t'] + step <= now_ms and min(b['o'], b['h'], b['l'], b['c']) > 0:
                out.append(b)
        return sorted(out, key=lambda b: b['t'])
    except Exception:
        return None


def fetch_price(fetch, pos):
    try:
        sym = pos.get('raw_symbol') or f"{pos['sym']}-USDT"
        doc = fetch(PRICE_URL, {'symbol': sym})
        d = (doc or {}).get('data')
        d = d[0] if isinstance(d, list) and d else d
        px = _f(d.get('price') if isinstance(d, dict) else None)
        return px if px > 0 else None
    except Exception:
        return None


def conditions(pos, price, stop, has_stop, cfg, age_min=None):
    """-> 列表（条件、文本）。纯函数：无查询。"""
    out, side, entry, sym = [], pos['side'], pos['entry'], pos['sym']
    head = f"{sym}-USDT {side}"
    # 4) 强平
    liq = pos.get('liq')
    if liq and price and entry:
        d_total = abs(liq - entry)
        d_left = (price - liq) if side == 'LONG' else (liq - price)
        if d_total > 0 and d_left <= float(cfg.get('liq_proximity', 0.3)) * d_total:
            out.append(('near_liq', f"🚨 {head}: 价格接近强平 — 距强平仅剩入场到强平距离的 {max(d_left, 0) / d_total * 100:.0f}% "
                                    f"(强平价 ≈{liq:g}, 现价 {price:g})。请追加保证金、减仓或平仓。"))
    # 1）无止损单
    if cfg.get('alert_no_stop', True) and has_stop is False and (age_min is None or age_min >= float(cfg.get('min_age_min', 3))):
        out.append(('no_stop', f"⚠️ {head}: 仓位没有止损单。请立即设置止损。"))
    # 2) 杠杆
    lev = pos.get('lev')
    if lev and lev > float(cfg.get('max_leverage', 10)):
        out.append(('lev', f"⚠️ {head}: 杠杆 {lev:g}× 高于上限 {float(cfg.get('max_leverage', 10)):g}×。请降低杠杆或减小仓位。"))
    # 3) +1R
    if stop and price and entry:
        r = (entry - stop) if side == 'LONG' else (stop - entry)           # R > 0 仅当止损在亏损方向
        if r > 0:
            target = entry + float(cfg.get('r_multiple', 1.0)) * r if side == 'LONG' else entry - float(cfg.get('r_multiple', 1.0)) * r
            if (price >= target) if side == 'LONG' else (price <= target):
                out.append(('plus_1r', f"✅ {head}: 价格已达 +{float(cfg.get('r_multiple', 1.0)):g}R (≈{target:g})。"
                                       f"建议平掉 50% 并将止损移至保本。"))
    return out


def run(state, acct, settings, fetch, env, now_ms, sent=None):
    """-> (notifications [(key, text)], info {'positions_checked','alerts'}）。除了计数器（由调用者打印）之外，不向日志写入任何内容。"""
    cfg = dict(DEFAULT, **(settings.get('position_watch') or {}))
    info = {'positions_checked': 0, 'alerts': 0, 'orders': None}
    if not cfg.get('enabled', True) or not acct or not acct.get('ok') or acct.get('positions') is None:
        return [], info
    positions = acct['positions']
    orders = acct.get('open_orders')                       # None -> 止损- 订单不可用：“否” 止损» 我们不同意
    info['orders'] = 'ok' if orders is not None else (acct.get('parts') or {}).get('orders', 'n/a')
    pw = state.setdefault('public_signals', {}).setdefault('pos_watch', {})
    seen = list(pw.get('seen') or _fresh_seen())
    known = set(seen)
    day = datetime.fromtimestamp(now_ms / 1000, timezone.utc).strftime('%Y-%m-%d')
    if pw.get('day') != day:
        pw['day'], pw['n'] = day, 0
    secret = (env.get('BINGX_SECRET_KEY') or '').strip()
    notes, prices_left = [], int(cfg.get('price_timeout_calls', 8))
    kl_left = int(cfg.get('kline_calls', 4))
    trc = settings.get('trailing_runner') or {}
    tcfg = {k: trc[k] for k in ('atr_mult', 'atr_period', 'alert_step_r') if k in trc}
    if trc and not trc.get('enabled', True):
        cfg['trail_hint'] = False
    for pos in positions:
        info['positions_checked'] += 1
        price = pos.get('mark')
        if not price and prices_left > 0:
            prices_left -= 1
            price = fetch_price(fetch, pos)
        stop, has_stop = stop_for(pos, orders)
        if stop is None and has_stop is not True:           # 备用电源 R— 止损 信号 机器人（如果 止损 否/订单不可用）
            stop = signal_stop(pos, sent, now_ms)
        age = (now_ms - pos['opened']) / 60_000 if pos.get('opened') else None
        conds = conditions(pos, price, stop, has_stop, cfg, age)
        # 原来的R： 止损 信号 bot（包括根据日志已经关闭的一个），否则尚未转移 止损-订单
        sig = signal_stop(pos, sent, now_ms, include_closed=True)
        r0 = None
        for st0 in (sig, stop):
            if st0:
                rr = (pos['entry'] - st0) if pos['side'] == 'LONG' else (st0 - pos['entry'])
                if rr > 0:
                    r0 = rr
                    break
        bst = be_stop(pos, orders)
        ph = pyramid_hint(pos, price, r0 if sig else None, bst, cfg) if bst else None
        if ph:
            conds.append(ph)
        cur = bst or (stop if has_stop else None)
        sd = 1 if pos['side'] == 'LONG' else -1
        if (cfg.get('trail_hint', True) and r0 and cur and price and sd * (price - pos['entry']) >= r0 * 0.5
                and kl_left > 0):
            kl_left -= 1
            frame = str(cfg.get('trail_frame', '1h'))
            th = trail_hint(pos, fetch_klines(fetch, pos, frame, now_ms), r0, cur, tcfg, frame)
            if th:
                conds.append(th)
        for cond, text in conds:
            h = _hid(secret, pos, cond)
            if h in known:
                continue
            if int(pw.get('n', 0)) >= int(cfg.get('max_alerts_per_day', 6)):
                continue                                   # 每日限额：请勿标记为“已见过” - 如果情况持续，我们稍后会提醒您
            seen.insert(0, h); known.add(h)
            pw['n'] = int(pw.get('n', 0)) + 1
            notes.append(('PRIVATE:POSWATCH:' + h, text))
            info['alerts'] += 1
    pw['seen'] = seen[:SEEN_LEN]
    return notes, info
