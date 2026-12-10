"""Paper-only модели на публичных OI/funding данных BingX: OI_PRICE_EXPANSION_REAL_OI_{SHORT,LONG}_1H и BREAKOUT_OI_VOL_4H."""
from math import isfinite

from deriv_data import HOUR, oi_at

REAL_SHORT = 'OI_PRICE_EXPANSION_REAL_OI_SHORT_1H'
REAL_LONG = 'OI_PRICE_EXPANSION_REAL_OI_LONG_1H'
BREAKOUT = 'BREAKOUT_OI_VOL_4H'
NAMES = (REAL_SHORT, REAL_LONG, BREAKOUT)
H4 = 4 * HOUR
MIN_STOP, MAX_STOP = 0.02, 0.20


def _atr(bars, n=14):
    val = None
    for i, b in enumerate(bars):
        p = bars[i - 1]['c'] if i else b['c']
        tr = max(b['h'] - b['l'], abs(b['h'] - p), abs(b['l'] - p))
        val = tr if val is None else (val * (n - 1) + tr) / n
    return val


def _ema(vals, n):
    out, prev, a = [], vals[0], 2 / (n + 1)
    for v in vals:
        prev = a * v + (1 - a) * prev
        out.append(prev)
    return out


def real_oi(symbol, market, series, make, cfg):
    """(кандидаты, статусы). OI берётся из собственного ряда снимков (state.oi_series), а не из прокси по объёму.
    SHORT: свеча вниз >= 0.5% + рост OI >= oi_min_change_pct + объём >= 1.4x (как live-прокси, но с плотным рядом OI).
    LONG: зеркало — новый максимум за 24 бара + рост OI + свеча вверх >= 0.5% + объём >= 1.4x + аптренд 1h (EMA20 > EMA50, close > EMA50)."""
    status = {REAL_SHORT: 'DATA_MISSING', REAL_LONG: 'DATA_MISSING'}
    h = market.get((symbol, '1h'))
    rows = (series or {}).get(symbol) or []
    if not h or len(h) < 70:
        return [], status
    b = h[-1]
    oi_open = oi_at(rows, b['t'], 14 * 60_000)
    oi_close = oi_at(rows, b['t'] + HOUR, 30 * 60_000)
    if not oi_open or not oi_close:
        status = {k: 'OI_SAMPLES_MISSING' for k in status}
        return [], status
    change = (oi_close / oi_open - 1) * 100
    avg_v = sum(x['v'] for x in h[-21:-1]) / 20
    ratio = b['v'] / avg_v if avg_v > 0 else 0
    move = (b['c'] / b['o'] - 1) * 100
    closes = [x['c'] for x in h[-80:]]
    e20, e50 = _ema(closes, 20)[-1], _ema(closes, 50)[-1]
    new_high = b['c'] > max(x['h'] for x in h[-25:-1])
    min_oi = float(cfg.get('oi_min_change_pct', 1.0))
    out = []
    status = {REAL_SHORT: 'CHECKED_NO_SIGNAL', REAL_LONG: 'CHECKED_NO_SIGNAL'}
    checks = ((REAL_SHORT, 'SHORT', change >= min_oi and move <= -0.5 and ratio >= 1.4),
              (REAL_LONG, 'LONG', change >= min_oi and move >= 0.5 and ratio >= 1.4 and new_high
               and e20 > e50 and b['c'] > e50))
    for name, side, ok in checks:
        if not ok:
            continue
        z = make(name, symbol, '1h', h, side, 1.5, 1.5)
        if z:
            z['oi_change_pct_observed'] = round(change, 3)
            out.append(z)
            status[name] = 'CANDIDATE'
        else:
            status[name] = 'STOP_OUT_OF_RANGE'
    return out, status


def breakout_oi(symbol, market, series, cfg):
    """Пробой 20-барного канала Дончиана на 4H + объём >= 1.5x + рост OI >= min за 1–3 4H-бара. Обе стороны.
    Стоп: дальше из (противоположный край пробойной свечи, 1.5 ATR), >= 2% иначе пропуск; RR 2; выход по времени — 12 баров."""
    status = {BREAKOUT: 'DATA_MISSING'}
    f = market.get((symbol, '4h'))
    n = int(cfg.get('breakout_donchian', 20))
    if not f or len(f) < n + 16:
        return [], status
    b, prev = f[-1], f[-n - 1:-1]
    avg_v = sum(x['v'] for x in prev) / n
    if avg_v <= 0:
        return [], status
    hi, lo = max(x['h'] for x in prev), min(x['l'] for x in prev)
    side = 'LONG' if b['c'] > hi else ('SHORT' if b['c'] < lo else None)
    status[BREAKOUT] = 'CHECKED_NO_SIGNAL'
    if not side or b['v'] < float(cfg.get('breakout_vol_ratio', 1.5)) * avg_v:
        return [], status
    rows = (series or {}).get(symbol) or []
    t_close = b['t'] + H4
    oi_close = oi_at(rows, t_close, 30 * 60_000)
    changes = []
    for k in cfg.get('breakout_oi_lookback_bars', [1, 2, 3]):
        prev_oi = oi_at(rows, t_close - int(k) * H4, 20 * 60_000)
        if oi_close and prev_oi:
            changes.append((oi_close / prev_oi - 1) * 100)
    if not changes:
        status[BREAKOUT] = 'OI_SAMPLES_MISSING'
        return [], status
    best = max(changes)
    if best < float(cfg.get('breakout_min_oi_change_pct', 2.0)):
        return [], status
    atr = _atr(f[-60:])
    c = b['c']
    dist = max((c - b['l']) if side == 'LONG' else (b['h'] - c), 1.5 * atr)
    if not (isfinite(dist) and MIN_STOP <= dist / c <= MAX_STOP):
        status[BREAKOUT] = 'STOP_OUT_OF_RANGE_MIN_2PCT'
        return [], status
    stop = c - dist if side == 'LONG' else c + dist
    take = c + 2 * dist if side == 'LONG' else c - 2 * dist
    if min(stop, take) <= 0:
        return [], status
    status[BREAKOUT] = 'CANDIDATE'
    return [dict(strategy=BREAKOUT, symbol=symbol, source='BingX', frame='4h', side=side, signal_open_ms=b['t'],
                 reference_close=c, stop=stop, take=take, breakout_level=hi if side == 'LONG' else lo,
                 oi_change_pct_observed=round(best, 3))], status
