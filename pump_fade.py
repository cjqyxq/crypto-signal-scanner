"""PUMP_FADE_SHORT_15M_1H — «Отскок после пампа на слабом фоне», ТОЛЬКО paper (в Telegram не уходит, live не бывает).

1) Памп: за последние 2–8 часов (15m/1h-свечи) символ вырос >= pump_min_pct (15%) от локального минимума до последующего максимума
   (30%+ тоже считается). Широкая вселенная: все USDT-перпетуалы BingX с оборотом >= min_quote_volume_usd; предварительно отбираются по
   тикеру (high24h/low24h − 1 >= порога) — один запрос на всех, затем 15m-свечи только для отобранных.
   Пометка «launchpad/high-vol»: ATR% (1h) >= atr_tag_pct или история короче new_listing_days дневных свечей (новые листинги).
2) Триггер слабости (последняя закрытая свеча 15m или 1h): отбой от сопротивления (максимум пампа или недавний свинг-хай): верхняя тень
   >= 50% диапазона свечи ИЛИ закрытие обратно под уровнем; объём последних 3 баров < 75% (`vol_decline_ratio`) среднего объёма баров
   пампа; медвежья свеча (close < open) с закрытием в нижней половине диапазона. Нужно любые 2 из 3 признаков (`min_signs`).
3) Вход — шорт по закрытию триггера; стоп выше максимума пампа + буфер, но не ближе 2% (правило минимального стопа); цели 1R/2R; выход по
   времени — как у модели на этом ТФ. Все фильтры режима BTC/шока лишь АННОТИРУЮТСЯ (what-if), вход не блокируют."""
import time
from concurrent.futures import ThreadPoolExecutor
from math import isfinite

from deriv_data import NON_CRYPTO_RE, STABLES, _ok

NAME = 'PUMP_FADE_SHORT_15M_1H'
M15, H1, D1 = 900_000, 3_600_000, 86_400_000
KLINE = 'https://open-api.bingx.com/openApi/swap/v3/quote/klines'
DEFAULT = {'enabled': True, 'pump_min_pct': 15.0, 'pump_min_hours': 2, 'pump_max_hours': 8, 'min_quote_volume_usd': 300000,
           'max_deep_checks': 70, 'workers': 4, 'pace_s': 0.05, 'time_budget_s': 45,
           'wick_frac': 0.5, 'level_tol_pct': 1.0, 'vol_decline_ratio': 0.75, 'min_signs': 2, 'vol_recent_bars': 3,
           'stop_buffer_pct': 0.3, 'min_stop_pct': 2.0, 'max_stop_pct': 20.0,
           'atr_tag_pct': 4.0, 'new_listing_days': 60, 'age_recheck_hours': 24}


def parse_klines(doc, now_ms, step):
    """Закрытые свечи BingX v3 -> [{'t','o','h','l','c','v'}] по возрастанию."""
    if not _ok(doc):
        raise ValueError('klines: bad response')
    out = []
    for r in doc.get('data') or []:
        try:
            t = int(r['time'])
            b = {'t': t, 'o': float(r['open']), 'h': float(r['high']), 'l': float(r['low']), 'c': float(r['close']),
                 'v': float(r.get('volume', 0))}
        except (KeyError, TypeError, ValueError):
            continue
        if t + step <= now_ms and min(b['o'], b['h'], b['l'], b['c']) > 0:
            out.append(b)
    return sorted(out, key=lambda b: b['t'])


def universe_prefilter(raw_doc, cfg):
    """Тикер BingX -> список символов, у которых за 24ч high/low − 1 >= порога пампа (широкая вселенная без отсечения топ-N)."""
    if not _ok(raw_doc):
        return []
    out = []
    for r in raw_doc.get('data') or []:
        pair = r.get('symbol', '') if isinstance(r, dict) else ''
        if not pair.endswith('-USDT'):
            continue
        sym = pair[:-5]
        if not sym or sym in STABLES or NON_CRYPTO_RE.match(sym):
            continue
        try:
            hi, lo, qv = float(r['highPrice']), float(r['lowPrice']), float(r['quoteVolume'])
        except (KeyError, TypeError, ValueError):
            continue
        if not (isfinite(hi) and isfinite(lo) and lo > 0) or qv < float(cfg.get('min_quote_volume_usd', 300000)):
            continue
        if (hi / lo - 1) * 100 >= float(cfg.get('pump_min_pct', 15.0)):
            out.append((qv, sym))
    out.sort(reverse=True)
    return [s for _, s in out]


def find_pump(bars15, cfg):
    """Памп по 15m-свечам: максимум в пределах последних pump_max_hours, минимум — в окне pump_min..pump_max часов до него и раньше него.
    -> {'gain_pct','low','high','low_i','high_i'} либо None."""
    n = len(bars15)
    if n < 12:
        return None
    max_bars = int(float(cfg['pump_max_hours']) * 4)
    min_bars = int(float(cfg['pump_min_hours']) * 4)
    max_gap = max_bars - 1                                           # от минимума до максимума не больше 8 часов
    best = None
    for i in range(n):                                               # i — бар локального минимума
        if n - 1 - i > max_bars + 8:                                 # памп должен быть «недавним»
            continue
        low = bars15[i]['l']
        j_lo, j_hi = i + min_bars, min(n - 1, i + max_gap)
        if j_lo > n - 1 or low <= 0:
            continue
        top_j = max(range(j_lo, j_hi + 1), key=lambda k: bars15[k]['h'])
        top = bars15[top_j]['h']
        # «начало пампа»: ПОСЛЕДНИЙ бар, чей минимум не выше low + 2% (иначе плоская база до резкого скачка растягивает окно)
        start = max(k for k in range(i, top_j) if bars15[k]['l'] <= low * 1.02)
        if top_j - start < min_bars:
            continue
        gain = (top / low - 1) * 100
        if gain >= float(cfg['pump_min_pct']) and (best is None or gain > best['gain_pct']):
            best = {'gain_pct': gain, 'low': low, 'high': top, 'low_i': start, 'high_i': top_j}
    return best


def _atr_pct_1h(bars1h, n=14):
    if len(bars1h) < n + 1:
        return None
    trs = []
    for i in range(1, len(bars1h)):
        p = bars1h[i - 1]['c']
        trs.append(max(bars1h[i]['h'] - bars1h[i]['l'], abs(bars1h[i]['h'] - p), abs(bars1h[i]['l'] - p)))
    atr = sum(trs[:n]) / n
    for tr in trs[n:]:
        atr = (atr * (n - 1) + tr) / n
    return atr / bars1h[-1]['c'] * 100


def aggregate_1h(bars15):
    out, cur = [], None
    for b in bars15:
        key = b['t'] // H1 * H1
        cur_n = (cur or {}).get('nb', 0)
        if cur is None or cur['t'] != key:
            if cur is not None:
                out.append(cur)
            cur = dict(b, t=key, nb=1)
        else:
            cur['nb'] = cur_n + 1
            cur['h'] = max(cur['h'], b['h']); cur['l'] = min(cur['l'], b['l']); cur['c'] = b['c']; cur['v'] += b['v']
    if cur is not None:
        out.append(cur)
    return out


def _resistance_levels(bars, i_trig, pump_high):
    """Максимум пампа и недавние свинг-хаи (локальные максимумы) до триггера."""
    lv = [pump_high]
    lo = max(1, i_trig - 12)
    for k in range(lo, i_trig - 1):
        if bars[k]['h'] >= bars[k - 1]['h'] and bars[k]['h'] >= bars[k + 1]['h']:
            lv.append(bars[k]['h'])
    return lv


def weakness_trigger(bars, pump_high, pump_start_i_by_time, cfg):
    """Триггер слабости на последней закрытой свече списка bars (15m или 1h). -> dict с деталями либо None.

    Три признака: (1) отбой от сопротивления (верхняя тень >= wick_frac диапазона у уровня ИЛИ закрытие обратно под уровнем),
    (2) объём последних vol_recent_bars баров < vol_decline_ratio (по умолчанию 75%) среднего объёма баров пампа,
    (3) медвежья свеча с закрытием в нижней половине диапазона. Нужно >= min_signs (по умолчанию 2) из 3."""
    if len(bars) < 8:
        return None
    b = bars[-1]
    rng = b['h'] - b['l']
    if rng <= 0:
        return None
    bearish = bool(b['c'] < b['o'] and (b['c'] - b['l']) <= 0.5 * rng)      # (3) медвежья, закрытие в нижней половине
    tol = float(cfg['level_tol_pct']) / 100
    upper_wick = b['h'] - max(b['o'], b['c'])
    levels = _resistance_levels(bars, len(bars) - 1, pump_high)
    touched = [L for L in levels if b['h'] >= L * (1 - tol)]
    lvl = max(touched) if touched else pump_high
    wick_ok = bool(touched and upper_wick >= float(cfg['wick_frac']) * rng and b['h'] >= lvl * (1 - tol))
    close_back = bool(touched and b['c'] < lvl <= b['h'])
    rejection = wick_ok or close_back                                         # (1) отбой от уровня
    recent = bars[-int(cfg['vol_recent_bars']) - 1:-1]
    pump_bars = [x for x in bars if pump_start_i_by_time <= x['t'] < b['t']]
    vol_ratio = None
    volume_ok = False                                                          # (2) спад объёма
    if recent and len(pump_bars) >= 3:
        v_recent = sum(x['v'] for x in recent) / len(recent)
        v_pump = sum(x['v'] for x in pump_bars) / len(pump_bars)
        if v_pump > 0:
            vol_ratio = round(v_recent / v_pump, 3)
            volume_ok = v_recent < float(cfg['vol_decline_ratio']) * v_pump
    signs = [n for n, ok in (('rejection', rejection), ('volume', volume_ok), ('bearish', bearish)) if ok]
    if len(signs) < int(cfg.get('min_signs', 2)):
        return None
    return {'wick_frac': round(upper_wick / rng, 3), 'close_back_below': bool(close_back), 'level': lvl,
            'vol_ratio': vol_ratio, 'signs': signs, 'signs_n': len(signs)}


def candidate(symbol, bars15, now_ms, cfg, tags=None):
    """-> (кандидат | None, статус). bars15 — закрытые 15m-свечи. Проверяются триггеры 15m и 1h."""
    c = dict(DEFAULT, **(cfg or {}))
    if len(bars15) < 36:
        return None, 'DATA_MISSING'
    pump = find_pump(bars15, c)
    if not pump:
        return None, 'NO_PUMP'
    low_t = bars15[pump['low_i']]['t']
    variants = [('15m', bars15)]
    h1 = aggregate_1h(bars15)
    if h1 and h1[-1].get('nb') == 4:
        variants.append(('1h', h1))
    for frame, bars in variants:
        trig = weakness_trigger(bars, pump['high'], low_t, c)
        if not trig:
            continue
        px = bars[-1]['c']
        stop = pump['high'] * (1 + float(c['stop_buffer_pct']) / 100)
        stop = max(stop, px * (1 + float(c['min_stop_pct']) / 100))          # правило минимального стопа 2%
        sp = (stop - px) / px * 100
        if sp > float(c['max_stop_pct']):
            return None, 'STOP_TOO_WIDE'
        risk = stop - px
        z = dict(strategy=NAME, symbol=symbol, source='BingX', frame=frame, side='SHORT', signal_open_ms=bars[-1]['t'],
                 reference_close=px, stop=stop, take=px - 2 * risk,
                 pump_gain_pct=round(pump['gain_pct'], 2), pump_high=pump['high'], pump_low=pump['low'],
                 stop_pct_actual=round(sp, 3), trigger_tf=frame, trigger_wick_frac=trig['wick_frac'],
                 trigger_close_back=trig['close_back_below'], trigger_vol_ratio=trig['vol_ratio'],
                 trigger_signs=trig['signs'])
        z.update(tags or {})
        z['pump_target_1r'] = px - risk
        return z, 'CANDIDATE'
    return None, 'NO_WEAKNESS'


def scan(state, now_ms, cfg, fetch, sleep=time.sleep):
    """Широкая вселенная -> кандидаты. -> (список кандидатов, info). Никогда не бросает исключений."""
    c = dict(DEFAULT, **(cfg or {}))
    info = {'prefiltered': 0, 'checked': 0, 'candidates': 0, 'errors': [], 'status': 'OK'}
    if not c.get('enabled', True):
        info['status'] = 'DISABLED'
        return [], info
    try:
        syms = universe_prefilter(fetch(KLINE.replace('/v3/quote/klines', '/v2/quote/ticker'), {}), c)
    except Exception as e:
        info['status'] = 'TICKER_ERROR_' + type(e).__name__
        return [], info
    info['prefiltered'] = len(syms)
    syms = syms[:int(c['max_deep_checks'])]
    st = state.setdefault('pump_fade', {})
    ages = st.setdefault('age', {})
    t0 = time.time()

    def one(sym):
        sleep(float(c['pace_s']))
        b15 = parse_klines(fetch(KLINE, {'symbol': sym + '-USDT', 'interval': '15m', 'limit': 60}), now_ms, M15)
        return sym, b15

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
    for sym, b15 in results:
        info['checked'] += 1
        try:
            z, status = candidate(sym, b15, now_ms, c)
        except Exception as e:
            if len(info['errors']) < 5:
                info['errors'].append('cand:' + type(e).__name__)
            continue
        if not z:
            continue
        tags = {}
        atrp = _atr_pct_1h(aggregate_1h(b15))
        if atrp is not None:
            tags['atr_pct_1h'] = round(atrp, 2)
        a = ages.get(sym)
        if not a or now_ms - a[0] > float(c['age_recheck_hours']) * H1:
            try:
                d = parse_klines(fetch(KLINE, {'symbol': sym + '-USDT', 'interval': '1d', 'limit': int(c['new_listing_days']) + 5}),
                                 now_ms, D1)
                a = [now_ms, len(d)]
                ages[sym] = a
            except Exception:
                a = None
        new_listing = bool(a and a[1] < int(c['new_listing_days']))
        tags['launchpad_high_vol'] = bool(new_listing or (atrp is not None and atrp >= float(c['atr_tag_pct'])))
        tags['new_listing'] = new_listing
        z.update(tags)
        out.append(z)
    info['candidates'] = len(out)
    info['seconds'] = round(time.time() - t0, 1)
    return out, info
