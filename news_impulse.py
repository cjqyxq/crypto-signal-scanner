"""NEWS_IMPULSE_15M — 仅纸质的“脉冲 + 首次回调”模型（双方）。 Telegram 不会消失，限制 止损 ≥2% 不适用
（真实的 止损% 写入journal/stop_pct）。
脉冲：15m-K线 与|盈利能力| >= 阈值（主要 2% / 中音 4%，可配置；或 body >= atr_mult×ATR14 且 |yield| >= min_abs），
成交量 >= vol_ratio × 前 20 个柱的平均值，如果存在一系列 OI，则 OI 会增长（否则不需要 OI，写为 oi_known=false）。
入场：首次回调 38-50% K线 其后 1-4 个小节内的脉冲，沿脉冲方向（log 入场 到下一个柱的开盘价）。
止损：位于底部（长）/顶部（短）脉冲之后 K线 (stop_mode='low') 或超出其中间 (stop_mode='mid'); RR 2； 出场 到了8小节。"""
NAME = 'NEWS_IMPULSE_15M'
STEP = 900_000
MAJORS = frozenset({'BTC', 'ETH', 'SOL', 'BNB', 'XRP'})
DEFAULT = {'enabled': True, 'majors_pct': 2.0, 'alts_pct': 4.0, 'atr_mult': 2.0, 'min_abs_pct': 1.5, 'vol_ratio': 3.0,
           'min_retrace': 0.38, 'max_retrace': 0.50, 'max_pullback_bars': 4, 'stop_mode': 'low', 'rr': 2.0,
           'oi_required_if_available': True, 'min_stop_pct': 0.3, 'max_stop_pct': 20.0}


def _atr(bars, n=14):
    val = None
    for i, b in enumerate(bars):
        p = bars[i - 1]['c'] if i else b['c']
        tr = max(b['h'] - b['l'], abs(b['h'] - p), abs(b['l'] - p))
        val = tr if val is None else (val * (n - 1) + tr) / n
    return val


def _oi_change(rows, t0, t1):
    from deriv_data import oi_at
    a, b = oi_at(rows, t0, 10 * 60_000), oi_at(rows, t1, 10 * 60_000)
    return (b / a - 1) * 100 if a and b else None


def candidates(symbol, market, series, cfg=None):
    """->（候选人名单、状态）。候选 - paper_journal.register 格式的字典（来源 BingX，帧 15m）。"""
    c = dict(DEFAULT, **(cfg or {}))
    status = {NAME: 'DATA_MISSING'}
    if not c.get('enabled', True):
        return [], {NAME: 'DISABLED'}
    bars = market.get((symbol, '15m'))
    if not bars or len(bars) < 40:
        return [], status
    status[NAME] = 'CHECKED_NO_SIGNAL'
    P = bars[-1]
    thr = float(c['majors_pct'] if symbol in MAJORS else c['alts_pct'])
    for k in range(1, int(c['max_pullback_bars']) + 1):       # k = 从推动柱到回撤柱的柱数（含）
        idx = len(bars) - 1 - k
        if idx < 22:
            break
        I = bars[idx]
        ret = (I['c'] / I['o'] - 1) * 100
        if ret == 0:
            continue
        atr = _atr(bars[max(0, idx - 60):idx])
        body = abs(I['c'] - I['o'])
        big = abs(ret) >= thr or (atr and body >= float(c['atr_mult']) * atr and abs(ret) >= float(c['min_abs_pct']))
        if not big:
            continue
        avg_v = sum(x['v'] for x in bars[idx - 20:idx]) / 20
        if avg_v <= 0 or I['v'] < float(c['vol_ratio']) * avg_v:
            continue
        long_ = ret > 0
        rng = I['h'] - I['l']
        if rng <= 0:
            continue
        # 脉冲后每根柱线的回滚深度： LONG - 从高点向下脉冲，SHORT - 从低点向上
        def depth(b):
            return (I['h'] - b['l']) / rng if long_ else (b['h'] - I['l']) / rng
        after = bars[idx + 1:]
        depths = [depth(b) for b in after]
        first = next((i for i, d in enumerate(depths) if d >= float(c['min_retrace'])), None)
        if first is None or first != len(after) - 1:           # 回滚应该恰好发生在最后一个关闭的柱上（第一次回滚）
            continue
        if depths[-1] > float(c['max_retrace']):
            status[NAME] = 'PULLBACK_TOO_DEEP'
            continue
        rows = (series or {}).get(symbol) or []
        oi_ch = _oi_change(rows, I['t'], I['t'] + STEP) if rows else None
        if c.get('oi_required_if_available', True) and oi_ch is not None and oi_ch <= 0:
            status[NAME] = 'OI_NOT_RISING'
            continue
        px = P['c']
        stop = (I['l'] if c['stop_mode'] != 'mid' else (I['h'] + I['l']) / 2) if long_ else \
               (I['h'] if c['stop_mode'] != 'mid' else (I['h'] + I['l']) / 2)
        dist = abs(px - stop)
        if not (px > 0 and (long_ and stop < px or not long_ and stop > px)):
            status[NAME] = 'STOP_INVALID'
            continue
        sp = dist / px * 100
        if not (float(c['min_stop_pct']) <= sp <= float(c['max_stop_pct'])):
            status[NAME] = 'STOP_OUT_OF_RANGE'
            continue
        take = px + float(c['rr']) * dist if long_ else px - float(c['rr']) * dist
        if take <= 0:
            continue
        status[NAME] = 'CANDIDATE'
        z = dict(strategy=NAME, symbol=symbol, source='BingX', frame='15m', side='LONG' if long_ else 'SHORT',
                 signal_open_ms=P['t'], reference_close=px, stop=stop, take=take,
                 impulse_ret_pct=round(ret, 2), impulse_vol_ratio=round(I['v'] / avg_v, 2),
                 impulse_open_ms=I['t'], pullback_depth=round(depths[-1], 3), pullback_bars=k,
                 stop_pct_actual=round(sp, 3), oi_known=oi_ch is not None)
        if oi_ch is not None:
            z['oi_change_pct_observed'] = round(oi_ch, 3)
        return [z], status
    return [], status
