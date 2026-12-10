"""NEWS_IMPULSE_15M — paper-only модель «импульс + первый откат» (обе стороны). Telegram не уходит, лимит стопа ≥2% НЕ применяется
(реальный стоп% пишется в journal/stop_pct).
Импульс: 15m-свеча с |доходностью| >= порога (мажоры 2% / альты 4%, настраивается; либо тело >= atr_mult×ATR14 и |доходность| >= min_abs),
объём >= vol_ratio × среднее 20 предыдущих баров, OI растёт, если ряд OI есть (иначе OI не требуется и это пишется в oi_known=false).
Вход: ПЕРВЫЙ откат на 38–50% свечи импульса в течение 1–4 баров после неё, по направлению импульса (журнал входит по open следующего бара).
Стоп: за низом (LONG) / верхом (SHORT) импульсной свечи (stop_mode='low') либо за её серединой (stop_mode='mid'); RR 2; выход по времени 8 баров."""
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
    """-> (список кандидатов, статус). Кандидат — dict в формате paper_journal.register (source BingX, frame 15m)."""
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
    for k in range(1, int(c['max_pullback_bars']) + 1):       # k = число баров от импульса до откатного бара (включительно)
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
        # глубина отката каждого бара после импульса: LONG — от high импульса вниз, SHORT — от low вверх
        def depth(b):
            return (I['h'] - b['l']) / rng if long_ else (b['h'] - I['l']) / rng
        after = bars[idx + 1:]
        depths = [depth(b) for b in after]
        first = next((i for i, d in enumerate(depths) if d >= float(c['min_retrace'])), None)
        if first is None or first != len(after) - 1:           # откат должен случиться именно на последнем закрытом баре (первый откат)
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
