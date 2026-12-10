"""4H-фильтры тренда как АННОТАЦИИ сигналов (никогда не блокируют): EMA50/EMA200, RSI14, Supertrend(10,3).
Используются уже загруженные 4H-свечи BingX (market[(символ,'4h')], 500 баров) — дополнительных запросов нет.
Берутся только свечи, закрытые к моменту входа сигнала. Значения флагов: 'PASS' / 'FAIL' / 'NA'."""
from math import isfinite

H4 = 14_400_000
FRAME_MS = {'15m': 900_000, '30m': 1_800_000, '1h': 3_600_000, '4h': 14_400_000}


def ema(vals, n):
    out, prev, a = [], vals[0], 2 / (n + 1)
    for v in vals:
        prev = a * v + (1 - a) * prev
        out.append(prev)
    return out


def rsi(closes, n=14):
    """RSI по Уайлдеру; None, если баров мало."""
    if len(closes) < n + 1:
        return None
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
    if al == 0:
        return 100.0 if ag > 0 else 50.0
    return 100 - 100 / (1 + ag / al)


def supertrend_dir(bars, period=10, mult=3.0):
    """+1 (восходящий) / -1 (нисходящий) на последней свече; None, если баров мало."""
    if len(bars) < period + 5:
        return None
    trs, atr = [], None
    fu = fl = None
    d = 1
    prev_close = bars[0]['c']
    for i, b in enumerate(bars):
        tr = max(b['h'] - b['l'], abs(b['h'] - prev_close), abs(b['l'] - prev_close)) if i else b['h'] - b['l']
        trs.append(tr)
        if i + 1 == period:
            atr = sum(trs) / period
        elif i + 1 > period:
            atr = (atr * (period - 1) + tr) / period
        if atr is not None:
            hl2 = (b['h'] + b['l']) / 2
            bu, bl = hl2 + mult * atr, hl2 - mult * atr
            nfu = bu if (fu is None or bu < fu or prev_close > fu) else fu
            nfl = bl if (fl is None or bl > fl or prev_close < fl) else fl
            if fu is not None:
                if d == -1 and b['c'] > nfu:
                    d = 1
                elif d == 1 and b['c'] < nfl:
                    d = -1
            fu, fl = nfu, nfl
        prev_close = b['c']
    return d if fu is not None else None


def _pass(ok):
    return 'PASS' if ok else 'FAIL'


def annotate(row, market, cfg=None):
    """{'f_ema50','f_ema200','f_rsi','rsi4h','f_st'} либо {} (нет 4H-данных). LONG хочет цену выше EMA и Supertrend вверх,
    SHORT — ниже/вниз; RSI: LONG с RSI > 75 и SHORT с RSI < 25 помечаются FAIL."""
    cfg = cfg or {}
    bars = market.get((row['symbol'], '4h'))
    if not bars:
        return {}
    cutoff = row['signal_open_ms'] + FRAME_MS.get(row.get('frame'), 3_600_000)
    closed = [b for b in bars if b['t'] + H4 <= cutoff]
    if len(closed) < 30:
        return {}
    closes = [b['c'] for b in closed]
    price = closes[-1]
    long_ = row['side'].upper() == 'LONG'
    out = {}
    e50 = ema(closes, 50)[-1] if len(closes) >= 50 else None
    e200 = ema(closes, 200)[-1] if len(closes) >= 200 else None
    out['f_ema50'] = 'NA' if e50 is None else _pass((price > e50) == long_)
    out['f_ema200'] = 'NA' if e200 is None else _pass((price > e200) == long_)
    r = rsi(closes, 14)
    if r is None:
        out['f_rsi'] = 'NA'
    else:
        out['rsi4h'] = round(r)
        hi, lo = float(cfg.get('rsi_long_max', 75)), float(cfg.get('rsi_short_min', 25))
        out['f_rsi'] = _pass(not (r > hi if long_ else r < lo))
    st = supertrend_dir(closed, int(cfg.get('st_period', 10)), float(cfg.get('st_mult', 3.0)))
    out['f_st'] = 'NA' if st is None else _pass((st > 0) == long_)
    return out


MARK = {'PASS': '✅', 'FAIL': '❌', 'NA': '—'}


def line(fl):
    """Компактная строка для Telegram: «4H: EMA50 ✅ EMA200 ❌ RSI 58 ✅ ST ✅»; '' если данных нет."""
    if not fl or not any(k in fl for k in ('f_ema50', 'f_ema200', 'f_rsi', 'f_st')):
        return ''
    rsi_mark = '⚠️' if fl.get('f_rsi') == 'FAIL' else MARK.get(fl.get('f_rsi'), '—')
    rv = fl.get('rsi4h')
    return (f"4H: EMA50 {MARK.get(fl.get('f_ema50'), '—')} EMA200 {MARK.get(fl.get('f_ema200'), '—')} "
            f"RSI {rv if rv is not None else '—'} {rsi_mark} ST {MARK.get(fl.get('f_st'), '—')}")
