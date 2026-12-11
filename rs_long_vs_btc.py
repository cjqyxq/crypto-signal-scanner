"""RS_LONG_VS_BTC_DOWN_1H — «монета сильнее BTC, пока BTC падает». ТОЛЬКО paper (в Telegram не уходит, live не бывает).

Идея: при режиме BTC 4H = DOWNTREND/TRANSITION берём LONG по монетам, которые за последние N часов обогнали BTC на порог,
с подтверждением объёмом и трендом/структурой. Живой блок лонгов по режиму BTC (block_btc_4h_regimes_long) НЕ меняется: модель
только в paper_only_models, а режим/шок BTC пишутся аннотациями (what-if).

Правила на закрытых 1h-барах (как в бэктесте rs_long_backtest.py — одна и та же функция `signal`):
* Режим BTC 4H (market_regime_gate._asof_4h) ∈ regimes (по умолчанию DOWNTREND, TRANSITION).
* Относительная сила: доходность монеты за ret_hours часов − доходность BTC за те же часы ≥ min_outperf_pct (п.п.);
  собственная доходность монеты ≥ min_coin_ret_pct (по умолчанию > 0 — монета реально растёт); при btc_ret_max_pct задан — BTC ≤ порога.
* Объём сигнального бара ≥ min_vol_ratio × среднее за vol_bars предыдущих баров.
* Подтверждение: close > EMA(ema_bars) и/или структура (structure=True: пробой максимума предыдущих break_bars баров и
  higher-low: минимум последних 6 баров выше минимума 6 предыдущих).
* Стоп = max(min_stop_pct, atr_mult × ATR14 в %) ниже входа (не меньше 2%); стоп дальше max_stop_pct — пропуск.
* Тейк — служебный 2R по правилу журнала (with_full_stop_policy); учёт исхода — частичная фиксация 50% на +1R и трейлинг остатка
  (exit_sim.simulate_trail, trailing_runner), выход по времени для остатка не применяется.
* Одна открытая бумажная позиция на символ и модель (журнал). Комиссии/проскальзывание — как у остальных paper-моделей (FEE/SLIP).
Только GET публичных котировок BingX; ордера не ставятся."""
import time
from concurrent.futures import ThreadPoolExecutor
from math import isfinite

from deriv_data import NON_CRYPTO_RE, STABLES
from market_regime_gate import _asof_4h
from pump_fade import parse_klines

NAME = 'RS_LONG_VS_BTC_DOWN_1H'
H1 = 3_600_000
KLINE = 'https://open-api.bingx.com/openApi/swap/v3/quote/klines'
TICKER = 'https://open-api.bingx.com/openApi/swap/v2/quote/ticker'
# По умолчанию — вариант D_BTC_FALLING бэктеста (BTC за ret_hours действительно падает: ≤ −0.5%); см. README.
DEFAULT = {'enabled': True, 'regimes': ['DOWNTREND', 'TRANSITION'], 'ret_hours': 12, 'min_outperf_pct': 3.0,
           'min_coin_ret_pct': 0.0, 'btc_ret_max_pct': -0.5, 'vol_bars': 24, 'min_vol_ratio': 1.0,
           'ema_bars': 20, 'structure': False, 'break_bars': 12,
           'min_stop_pct': 2.0, 'atr_mult': 1.5, 'max_stop_pct': 10.0,
           'min_quote_volume_usd': 50000, 'max_symbols': 600, 'workers': 6, 'pace_s': 0.05, 'time_budget_s': 70,
           # ограничения нагрузки (в бэктесте те же): лучшие по обгону BTC за час, открытых бумажных сделок и новых за сутки
           'max_new_per_run': 3, 'max_open': 25, 'max_per_day': 24, 'open_now': 0}


def ema(vals, n):
    k = 2.0 / (n + 1)
    e = vals[0]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
    return e


def atr14(bars, n=14):
    trs = []
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i - 1]['c']
        trs.append(max(b['h'] - b['l'], abs(b['h'] - p), abs(b['l'] - p)))
    if len(trs) < n:
        return None
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def signal(symbol, bars, btc_bars, btc_regime, cfg=None):
    """-> (кандидат | None, статус). bars/btc_bars — закрытые 1h-свечи по возрастанию, последняя — сигнальная (одно время).
    btc_regime — режим BTC 4H на закрытие сигнального бара."""
    c = dict(DEFAULT, **(cfg or {}))
    n = int(c['ret_hours'])
    need = max(n + 1, int(c['vol_bars']) + 1, int(c['ema_bars']) * 2, 30)
    if len(bars) < need or len(btc_bars) < n + 1:
        return None, 'DATA_MISSING'
    b = bars[-1]
    if btc_bars[-1]['t'] != b['t'] or btc_bars[-1 - n]['t'] != bars[-1 - n]['t']:
        return None, 'TIME_MISMATCH'
    if btc_regime not in (c.get('regimes') or []):
        return None, 'BTC_REGIME'
    coin = (b['c'] / bars[-1 - n]['c'] - 1) * 100
    btc = (btc_bars[-1]['c'] / btc_bars[-1 - n]['c'] - 1) * 100
    if c.get('btc_ret_max_pct') is not None and btc > float(c['btc_ret_max_pct']):
        return None, 'BTC_NOT_FALLING'
    if coin < float(c['min_coin_ret_pct']) or coin - btc < float(c['min_outperf_pct']):
        return None, 'NOT_STRONGER'
    vb = int(c['vol_bars'])
    avg = sum(x['v'] for x in bars[-1 - vb:-1]) / vb
    vr = (b['v'] / avg) if avg > 0 else 0.0
    if vr < float(c['min_vol_ratio']):
        return None, 'LOW_VOLUME'
    closes = [x['c'] for x in bars]
    if c.get('ema_bars') and not c.get('structure'):
        if b['c'] <= ema(closes[-int(c['ema_bars']) * 3:], int(c['ema_bars'])):
            return None, 'BELOW_EMA'
    if c.get('structure'):
        kb = int(c['break_bars'])
        if b['c'] <= max(x['h'] for x in bars[-1 - kb:-1]):
            return None, 'NO_BREAKOUT'
        if min(x['l'] for x in bars[-6:]) <= min(x['l'] for x in bars[-12:-6]):
            return None, 'NO_HIGHER_LOW'
    a = atr14(bars[-60:])
    px = b['c']
    stop_pct = max(float(c['min_stop_pct']), float(c['atr_mult']) * (a / px * 100 if a else 0.0))
    if not isfinite(stop_pct) or stop_pct > float(c['max_stop_pct']):
        return None, 'STOP_TOO_WIDE'
    stop = px * (1 - stop_pct / 100)
    z = dict(strategy=NAME, symbol=symbol, source='BingX', frame='1h', side='LONG', signal_open_ms=b['t'],
             reference_close=px, stop=stop, take=px + 2 * (px - stop),
             rs_outperf_pct=round(coin - btc, 3), rs_coin_ret_pct=round(coin, 3), rs_btc_ret_pct=round(btc, 3),
             rs_vol_ratio=round(vr, 3), rs_btc_regime=btc_regime, stop_pct_actual=round(stop_pct, 3),
             rs_variant=c.get('_variant'))
    return z, 'CANDIDATE'


def universe(raw_doc, cfg):
    """Все крипто-USDT перпетуалы с оборотом >= порога (без отсечения топ-N), по убыванию оборота; BTC исключён."""
    if not isinstance(raw_doc, dict) or str(raw_doc.get('code', 0)) != '0':
        return []
    out = []
    for r in raw_doc.get('data') or []:
        pair = r.get('symbol', '') if isinstance(r, dict) else ''
        if not pair.endswith('-USDT'):
            continue
        sym = pair[:-5]
        if not sym or sym == 'BTC' or sym in STABLES or NON_CRYPTO_RE.match(sym):
            continue
        try:
            qv = float(r['quoteVolume'])
        except (KeyError, TypeError, ValueError):
            continue
        if qv >= float(cfg.get('min_quote_volume_usd', 100000)):
            out.append((qv, sym))
    out.sort(reverse=True)
    return [s for _, s in out]


def scan(state, now_ms, cfg, fetch, sleep=time.sleep):
    """-> (список кандидатов, info). Никогда не бросает исключений. Только GET публичных котировок."""
    c = dict(DEFAULT, **(cfg or {}))
    info = {'universe': 0, 'checked': 0, 'candidates': 0, 'errors': [], 'status': 'OK', 'by_status': {}, 'btc_regime': None}
    if not c.get('enabled', True):
        info['status'] = 'DISABLED'
        return [], info
    try:
        btc1 = parse_klines(fetch(KLINE, {'symbol': 'BTC-USDT', 'interval': '1h', 'limit': 120}), now_ms, H1)
        btc4 = parse_klines(fetch(KLINE, {'symbol': 'BTC-USDT', 'interval': '4h', 'limit': 120}), now_ms, 4 * H1)
        syms = universe(fetch(TICKER, {}), c)[:int(c['max_symbols'])]
    except Exception as e:
        info['status'] = 'DATA_ERROR_' + type(e).__name__
        return [], info
    if not btc1:
        info['status'] = 'NO_BTC_DATA'
        return [], info
    sig_t = btc1[-1]['t']
    regime = _asof_4h({('BTC', '4h'): btc4}, 'BTC', sig_t + H1).get('regime', 'UNKNOWN')
    info['btc_regime'] = regime
    info['universe'] = len(syms)
    if isinstance(state, dict) and (state.get('rs_long') or {}).get('last_sig') == sig_t:
        info['status'] = 'ALREADY_SCANNED_THIS_BAR'      # сигналы часового бара уже выданы в предыдущем запуске
        return [], info
    if regime not in (c.get('regimes') or []):
        info['status'] = 'BTC_REGIME_' + regime       # режим не подходит: монеты не запрашиваем
        return [], info
    t0 = time.time()

    def one(sym):
        sleep(float(c['pace_s']))
        return sym, parse_klines(fetch(KLINE, {'symbol': sym + '-USDT', 'interval': '1h', 'limit': 120}), now_ms, H1)

    results = []
    with ThreadPoolExecutor(max_workers=int(c['workers'])) as ex:
        futs = [ex.submit(one, s) for s in syms]
        for f in futs:
            if time.time() - t0 > float(c['time_budget_s']):
                info['errors'].append('time_budget')
                break
            try:
                results.append(f.result())
            except Exception as e:
                if len(info['errors']) < 5:
                    info['errors'].append(type(e).__name__)
    out = []
    for sym, bars in results:
        info['checked'] += 1
        try:
            if not bars or bars[-1]['t'] != sig_t:
                z, status = None, 'STALE'
            else:
                z, status = signal(sym, bars, btc1, regime, c)
        except Exception as e:
            z, status = None, 'ERROR_' + type(e).__name__
        info['by_status'][status] = info['by_status'].get(status, 0) + 1
        if z:
            out.append(z)
    out.sort(key=lambda z: -z['rs_outperf_pct'])
    day = time.strftime('%Y-%m-%d', time.gmtime(sig_t / 1000))
    st = state.setdefault('rs_long', {}) if isinstance(state, dict) else {}
    if st.get('day') != day:
        st['day'], st['n'] = day, 0
    room = min(int(c['max_new_per_run']), int(c['max_per_day']) - int(st.get('n', 0)),
               int(c['max_open']) - int(c.get('open_now') or 0))
    info['eligible'] = len(out)
    out = out[:max(room, 0)]
    st['n'] = int(st.get('n', 0)) + len(out)
    st['last_sig'] = sig_t if 'time_budget' not in info['errors'] else st.get('last_sig')
    info['candidates'] = len(out)
    info['seconds'] = round(time.time() - t0, 1)
    return out, info
