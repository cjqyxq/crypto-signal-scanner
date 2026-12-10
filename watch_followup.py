"""Experimental follow-up screening of BingX crash WATCH alerts.
Never an approved Phoenix 2.0 or validated short strategy; never places orders.
Maintains 72h event memory so checking continues after the threshold-cross bar.
"""
HOUR = 3_600_000
TTL = 72 * HOUR

def _ema(vals, period):
    a = 2 / (period + 1)
    out = vals[0]
    for v in vals[1:]:
        out = a * v + (1-a) * out
    return out

def _atr14(bars):
    val = None
    for i, b in enumerate(bars):
        p = bars[i-1]['c'] if i else b['c']
        tr = max(b['h']-b['l'], abs(b['h']-p), abs(b['l']-p))
        val = tr if val is None else (13*val+tr)/14
    return val


def evaluate(crash_by_symbol, marketdata, state, now_ms, disabled_models=frozenset()):
    events = state.setdefault('crash_followups', {})
    for symbol, watches in crash_by_symbol.items():
        for frame, event in watches:
            t = event['bar_close_ms']
            level = event['threshold_crossed_pct']
            old = events.get(symbol)
            if not old or t > old['trigger_close_ms'] or (t == old['trigger_close_ms'] and level > old['threshold_pct']):
                events[symbol] = {'trigger_close_ms':t, 'threshold_pct':level, 'source':'BingX',
                                  'first_seen_ms':now_ms, 'notified_screens':[]}
    rows = []
    alerts = []
    candidates = []
    btc = marketdata.get(('BTC','4h'))
    for symbol, event in list(events.items()):
        t = event['trigger_close_ms']
        if t > now_ms or now_ms-t > TTL:
            del events[symbol]
            continue
        bars = marketdata.get((symbol,'1h'))
        if not bars or len(bars)<75 or not btc or len(btc)<25:
            rows.append({'symbol':symbol,'status':'UNVERIFIED_NATIVE_DATA','threshold_pct':event['threshold_pct']})
            continue
        last = bars[-1]
        closed_ms = last['t']+HOUR
        if closed_ms <= t:
            rows.append({'symbol':symbol,'status':'WAIT_NEXT_COMPLETED_1H','threshold_pct':event['threshold_pct']})
            continue
        prev = bars[-2]
        v20 = sum(b['v'] for b in bars[-21:-1])/20
        ratio = last['v']/v20 if v20>0 else 0
        c = last['c']
        btc_close = [b['c'] for b in btc]
        btc_above_ema = btc_close[-1] >= _ema(btc_close,20)
        breakout = c>max(b['h'] for b in bars[-4:-1]) and c>last['o']
        breakdown = c<min(b['l'] for b in bars[-4:-1]) and c<last['o']
        phoenix = breakout and ratio>=1.2 and btc_above_ema
        # Parallel research arm isolates the BTC trend gate; never live.
        phoenix_no_btc = breakout and ratio>=1.2
        short = breakdown and ratio>=1.5 and not btc_above_ema
        result = {'symbol':symbol,'threshold_pct':event['threshold_pct'],
                  'trigger_close_ms':t,'evaluated_close_ms':closed_ms,
                  'price':c,'volume_ratio':round(ratio,3),
                  'btc_4h_above_ema20':btc_above_ema,
                  'long_breakout_3bar':breakout,
                  'short_breakdown_3bar':breakdown,
                  'long_volume_ge_1_2':ratio>=1.2,
                  'short_volume_ge_1_5':ratio>=1.5,
                  'phoenix_no_btc_experimental':'SCREEN_PASS' if phoenix_no_btc else 'WAIT',
                  'phoenix_long_experimental':'SCREEN_PASS' if phoenix else 'WAIT',
                  'continuation_short_experimental':'SCREEN_PASS' if short else 'WAIT',
                  'status':'EXPERIMENTAL_SCREEN_ONLY_NOT_VALIDATED'}
        rows.append(result)
        for direction, passed, arm in (('LONG',phoenix,'WATCH_PHOENIX_PROXY_LONG_1H'),
                                       ('LONG',phoenix_no_btc and not phoenix,'WATCH_PHOENIX_NO_BTC_PROXY_LONG_1H'),
                                       ('SHORT',short,'WATCH_CONTINUATION_PROXY_SHORT_1H')):
            if not passed or arm in disabled_models: continue
            # Signal is only the last COMPLETED 1H candle. Entry model uses
            # the following 1H OPEN; no same-bar fills or look-ahead.
            at = _atr14(bars)
            stop = c - 1.5*at if direction=='LONG' else c + 1.5*at
            risk = abs(c-stop)
            take = c + 1.5*risk if direction=='LONG' else c - 1.5*risk
            if at <= 0 or min(stop,take) <= 0 or not (.003 <= risk/c <= .25):
                continue
            strategy = arm
            candidates.append({'symbol':symbol, 'frame':'1h', 'source':'BingX',
                               'strategy':strategy, 'side':direction,
                               'signal_open_ms':last['t'], 'reference_close':c,
                               'stop':stop, 'take':take})
            key = f'WATCH_FOLLOWUP:{symbol}:{arm}:{t}'
            if key in state.get('notified', {}): continue
            alerts.append((key, '\n'.join([
                f'🧪 BingX WATCH follow-up: {symbol}USDT {arm}',
                f'Падение: порог {event["threshold_pct"]}% ; 1H close {c}',
                f'Объём {ratio:.2f}× ; BTC 4H EMA20 фильтр: {"выше" if btc_above_ema else "ниже"}',
                'ЭКСПЕРИМЕНТАЛЬНЫЙ ФИЛЬТР, НЕ торговый сигнал.',
                'Феникс 2.0 / SHORT правила и доходность НЕ валидированы.',
                'РЕАЛЬНЫЕ ОРДЕРА ЗАПРЕЩЕНЫ.'])))
    return rows, alerts, candidates
