"""强平：电报警报（通知）+ 两个纸模型 LIQ_CONTINUATION_15M / LIQ_REVERSAL_15M 的事件。
来源 1：公共 OKX /api/v5/public/liquidation-orders（按 uly，state=filled；USD = sz × ctVal × bkPx；每个币最后 ≤100 个事件）。
来源 2（如果无法从跑步者的 IP 中获得 OKX，则保留）：未平仓 BingX 每小时下降 + 价格变动（间接；仅提醒，无模型）。
方向语义：强平 多单(LONG)（强制出售）→“可能继续向下→观看” 空单(SHORT)»;
强平 空单(SHORT) →“可能的延续→观看 多单(LONG)“这是信息，而不是贸易订单。
警报窗口 - 15 分钟；每天不超过 max_per_day 警报（UTC），延迟（天，一刻钟），一般冷却时间。
1500 万条柱上的事件在状态['liq']['bars'] 中累积（仅市场交易量），并根据它们构建候选论文。"""
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

OKX = 'https://www.okx.com/api/v5/public/'
HOUR = 3_600_000
STEP = 900_000
CONT = 'LIQ_CONTINUATION_15M'
REV = 'LIQ_REVERSAL_15M'
NAMES = (CONT, REV)


def http_json(url, params, timeout=8):
    req = urllib.request.Request(url + '?' + urllib.parse.urlencode(params), headers={'User-Agent': 'WealthScanner/0.1'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def okx_events(fetch, sym, ctval_cache):
    """-> [(ts_ms, 'long'|'short', usd)] — 头寸的清算方。 OKX 错误引发异常。"""
    uly = sym + '-USDT'
    if sym not in ctval_cache:
        d = fetch(OKX + 'instruments', {'instType': 'SWAP', 'uly': uly})
        if str(d.get('code')) != '0' or not d.get('data'):
            raise ValueError('okx instruments ' + str(d.get('code')))
        ctval_cache[sym] = float(d['data'][0]['ctVal'])
    ct = ctval_cache[sym]
    d = fetch(OKX + 'liquidation-orders', {'instType': 'SWAP', 'uly': uly, 'state': 'filled', 'limit': 100})
    if str(d.get('code')) != '0':
        raise ValueError('okx liquidation ' + str(d.get('code')))
    out = []
    for blk in d.get('data') or []:
        for x in blk.get('details') or []:
            side = x.get('posSide')
            if side not in ('long', 'short'):
                side = 'long' if x.get('side') == 'sell' else 'short'
            out.append((int(x['ts']), side, float(x['sz']) * ct * float(x['bkPx'])))
    return out


def bucket(events):
    """{bar_t: {'long': usd, 'short': usd}} 15m 条。"""
    out = {}
    for ts, side, usd in events:
        b = out.setdefault(ts // STEP * STEP, {'long': 0.0, 'short': 0.0})
        b[side] += usd
    return out


def window_sum(events, now_ms, minutes):
    since = now_ms - minutes * 60_000
    s = {'long': 0.0, 'short': 0.0}
    for ts, side, usd in events:
        if ts >= since:
            s[side] += usd
    return s


def oi_proxy(state, market, sym, now_ms):
    """（oi_drop_pct，price_chg_pct）根据保存的 OI 系列和 15m/1h-约 60 分钟K线;如果没有数据则无。"""
    rows = (state.get('oi_series') or {}).get(sym) or []
    if len(rows) < 2:
        return None
    last = rows[-1]
    base = min(rows, key=lambda r: abs(r[0] - (last[0] - HOUR)))
    if abs(base[0] - (last[0] - HOUR)) > 20 * 60_000 or base[0] >= last[0] or base[1] <= 0:
        return None
    drop = (last[1] / base[1] - 1) * 100
    bars = sorted(market.get((sym, '15m')) or [], key=lambda b: b['t'])
    if len(bars) >= 6:
        ch = (bars[-1]['c'] / bars[-5]['c'] - 1) * 100
    else:
        bars = sorted(market.get((sym, '1h')) or [], key=lambda b: b['t'])
        if len(bars) < 3:
            return None
        ch = (bars[-1]['c'] / bars[-2]['c'] - 1) * 100
    return round(drop, 2), round(ch, 2)


def fmt_usd(v):
    return f'${v / 1e6:.1f}M' if v >= 1e6 else f'${v / 1e3:.0f}K'


def semantics(long_usd, short_usd, dominance=0.6):
    """（方向文本，主导侧 "long"|"short"|None）。"""
    tot = long_usd + short_usd
    if tot <= 0:
        return '', None
    if long_usd / tot >= dominance:
        return '多头被强平 → 可能继续下行 → 关注空单(SHORT)', 'long'
    if short_usd / tot >= dominance:
        return '空头被强平 → 可能继续上涨 → 关注多单(LONG)', 'short'
    return '强平混合，无明显失衡', None


def alert_text(window, per_coin, long_usd, short_usd, dominance):
    tot = long_usd + short_usd
    sem, _ = semantics(long_usd, short_usd, dominance)
    top = sorted(per_coin.items(), key=lambda kv: -kv[1])[:4]
    coins = ', '.join(f'{s} {fmt_usd(v)}' for s, v in top if v > 0)
    return (f"💥 强平（近 {window} 分钟, OKX）： 合计 ≈{fmt_usd(tot)} — 多单(LONG) {fmt_usd(long_usd)} / 空单(SHORT) {fmt_usd(short_usd)}. "
            f"按币种： {coins}. {sem}。OKX 仅覆盖部分市场，真实规模可能更大。仅供参考，不是交易信号。")


def run(state, market, now_ms, cfg, fetch=None, sleep=time.sleep):
    """->（通知[（键，文本）]，信息）。从不抛出异常。填充模型的状态['liq']['bars']。"""
    info = {'source': None, 'errors': [], 'checked': 0, 'coins_ok': 0}
    if not (cfg or {}).get('enabled', True):
        info['source'] = 'disabled'
        return [], info
    fetch = fetch or http_json
    day = datetime.fromtimestamp(now_ms / 1000, timezone.utc).strftime('%Y-%m-%d')
    st = state.setdefault('liq', {})
    st.setdefault('ctval', {}); st.setdefault('last_alert', 0); st.setdefault('bars', {})
    quarter = datetime.fromtimestamp(now_ms / 1000, timezone.utc).strftime('%H') + str(
        datetime.fromtimestamp(now_ms / 1000, timezone.utc).minute // 15)
    already = sum(1 for k in (state.get('notified') or {}) if k.startswith(f'LIQ:{day}:'))
    window = int(cfg.get('window_min', 15))
    thr = cfg.get('thresholds_usd') or {}
    dom = float(cfg.get('dominance', 0.6))
    per_coin, tot_long, tot_short, hits = {}, 0.0, 0.0, []
    okx_dead = False
    net_fail = 0
    fallback = []
    for i, sym in enumerate(cfg.get('symbols') or ['BTC', 'ETH', 'SOL']):
        info['checked'] += 1
        ev = None
        if not okx_dead:
            try:
                ev = okx_events(fetch, sym, st['ctval'])
                info['source'] = 'okx'
                info['coins_ok'] += 1
                net_fail = 0
            except Exception as e:
                code = getattr(e, 'code', None) or type(e).__name__
                if len(info['errors']) < 4:
                    info['errors'].append(f'okx:{code}')
                if not isinstance(e, ValueError):
                    net_fail += 1
                    if getattr(e, 'code', None) in (451, 403, 418, 429) or net_fail >= 2:
                        okx_dead = True                # 被 IP / 连续两次网络故障关闭 - 我们不尝试其余的硬币
        if ev is not None:
            bk = st['bars'].setdefault(sym, {})
            for t, v in bucket(ev).items():
                old = bk.get(str(t), {'long': 0.0, 'short': 0.0})
                bk[str(t)] = {'long': round(max(old['long'], v['long']), 0), 'short': round(max(old['short'], v['short']), 0)}
            for t in sorted(bk, key=int)[:-12]:
                del bk[t]
            w = window_sum(ev, now_ms, window)
            tot = w['long'] + w['short']
            per_coin[sym] = tot
            tot_long += w['long']; tot_short += w['short']
            if tot >= float(thr.get(sym, cfg.get('default_threshold_usd', 400_000))):
                hits.append(sym)
        else:
            fallback.append(sym)
        if i:
            sleep(0.15)
    out = []
    left = int(cfg.get('max_per_day', 2)) - already
    cooldown_ok = now_ms - st['last_alert'] >= float(cfg.get('cooldown_hours', 1)) * HOUR
    key = f'LIQ:{day}:{quarter}'
    total_hit = tot_long + tot_short >= float(cfg.get('total_threshold_usd', 4_000_000))
    if left > 0 and cooldown_ok and key not in (state.get('notified') or {}) and (hits or total_hit) and per_coin:
        out.append((key, alert_text(window, per_coin, tot_long, tot_short, dom)))
        st['last_alert'] = now_ms
        left -= 1
    # 仅当 OKX 根本不可用时才保留 OI
    if fallback and not per_coin and left > 0 and cooldown_ok and not out:
        for sym in fallback:
            px = oi_proxy(state, market, sym, now_ms)
            if px:
                info['source'] = info['source'] or 'oi_fallback'
                drop, ch = px
                if drop <= -float(cfg.get('oi_drop_pct', 1.5)) and abs(ch) >= float(cfg.get('oi_price_pct', 1.0)):
                    who = '多头被强平 → 可能继续下行 → 关注空单(SHORT)' if ch < 0 else '空头被强平 → 可能继续上涨 → 关注多单(LONG)'
                    out.append((f'LIQ:{day}:{sym}:{quarter}',
                                f"💥 疑似强平 {sym}（基于 BingX OI）：OI {drop:+.1f}%/小时, 价格 {ch:+.1f}% — "
                                f"疑似 {who}。间接信号（OKX 不可用）。仅供参考，不是交易信号。"))
                    st['last_alert'] = now_ms
                    break
    return out, info


def _atr(bars, n=14):
    val = None
    for i, b in enumerate(bars):
        p = bars[i - 1]['c'] if i else b['c']
        tr = max(b['h'] - b['l'], abs(b['h'] - p), abs(b['l'] - p))
        val = tr if val is None else (val * (n - 1) + tr) / n
    return val


def candidates(state, market, cfg):
    """基于累积 1500 万个事件的论文候选者。
    LIQ_CONTINUATION_15M：最后关闭的带有级联的 15m 柱（>= 阈值，偏斜 >= model_dominance）→ 交易到级联的一侧
      (强平 多单(LONG) → SHORT, 空单(SHORT) → LONG); 止损 1.5×ATR14，RR 2，8 条。
    LIQ_REVERSAL_15M：级联位于倒数第二根柱上，最后一根柱“收盘”（相对于级联：绿色且收盘价高于级联柱的收盘价）
      之后 强平 多单(LONG) / 红色及以下之后 空单(SHORT)) → 褪色； 止损 超出级联条的极值（最小 0.2%），RR 2、8 个条。
    -> (候选者名单, {名称: 状态})."""
    status = {CONT: 'NO_EVENTS', REV: 'NO_EVENTS'}
    out = []
    if not (cfg or {}).get('models', True):
        return out, {CONT: 'DISABLED', REV: 'DISABLED'}
    thr = cfg.get('thresholds_usd') or {}
    dom = float(cfg.get('model_dominance', 0.65))
    bars_state = (state.get('liq') or {}).get('bars') or {}
    for sym, bk in bars_state.items():
        bars = market.get((sym, '15m'))
        if not bars or len(bars) < 20 or not bk:
            continue
        limit = float(thr.get(sym, cfg.get('default_threshold_usd', 400_000)))
        last, prev = bars[-1], bars[-2]
        atr = _atr(bars[-60:])
        for casc, kind in ((last, 'cont'), (prev, 'rev')):
            ev = bk.get(str(casc['t']))
            if not ev:
                continue
            tot = ev['long'] + ev['short']
            if tot < limit or max(ev['long'], ev['short']) / tot < dom:
                continue
            dom_side = 'long' if ev['long'] >= ev['short'] else 'short'
            px = last['c']
            if kind == 'cont':
                side = 'SHORT' if dom_side == 'long' else 'LONG'
                dist = 1.5 * atr if atr else None
                name = CONT
            else:
                if dom_side == 'long':
                    ok = last['c'] > last['o'] and last['c'] > casc['c']
                    side, name = 'LONG', REV
                    stop = casc['l']
                else:
                    ok = last['c'] < last['o'] and last['c'] < casc['c']
                    side, name = 'SHORT', REV
                    stop = casc['h']
                if not ok:
                    status[REV] = 'NO_REVERSAL_CONFIRMATION'
                    continue
                dist = abs(px - stop)
            if not dist or dist / px < 0.002 or dist / px > 0.20:
                status[name] = 'STOP_OUT_OF_RANGE'
                continue
            stop_p = px - dist if side == 'LONG' else px + dist
            take = px + 2 * dist if side == 'LONG' else px - 2 * dist
            if min(stop_p, take) <= 0:
                continue
            status[name] = 'CANDIDATE'
            out.append(dict(strategy=name, symbol=sym, source='BingX', frame='15m', side=side, signal_open_ms=last['t'],
                            reference_close=px, stop=stop_p, take=take, stop_pct_actual=round(dist / px * 100, 3),
                            liq_long_usd=round(ev['long']), liq_short_usd=round(ev['short']), liq_bar_ms=casc['t']))
    return out, status
