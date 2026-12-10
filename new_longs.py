"""Две новые ЛОНГ-модели, только PAPER (в Telegram не отправляются, см. settings.json -> paper_only_models).

VP_SUPPORT_LONG_1H        — отскок от POC / VAL профиля объёма прошлого дня и прошлой недели.
OVERSOLD_HL_BREAK_LONG_1H — перепроданность -> higher low -> закрытие выше последнего локального максимума между ними.

Используются только закрытые нативные свечи BingX 1h (последняя свеча массива = сигнальная, закрытая).
Никаких ордеров; кандидат регистрируется в бумажном журнале как у остальных моделей
(вход — открытие следующей свечи, тейк пересчитывает paper_journal по своей политике 2:1).
"""
from math import isfinite

HOUR = 3_600_000
DAY = 24 * HOUR
NAMES = ('VP_SUPPORT_LONG_1H', 'OVERSOLD_HL_BREAK_LONG_1H')

BINS = 48                 # число ценовых ячеек профиля
VALUE_AREA = 0.70         # доля объёма в Value Area
VOL_RATIO_MIN = 1.3       # объём сигнальной свечи >= 1.3 x среднего за 20 баров
TOUCH_TOL = 0.001         # «касание» уровня: low <= level * (1 + 0.1%)
ATR_STOP_BUFFER = 0.15    # стоп ниже уровня на 0.15 ATR
MIN_STOP_FRAC = 0.02      # стоп не ближе 2% к цене сигнала
MAX_STOP_FRAC = 0.20
RR = 2.0
MIN_DAY_BARS = 20         # из 24 часов прошлого дня
MIN_WEEK_BARS = 120       # из 168 часов прошлых 7 суток

RSI_PERIOD = 14
RSI_OVERSOLD = 30.0
VWAP_WINDOW = 48          # скользящий VWAP по 48 часам
VWAP_ATR_MULT = 2.0       # close <= VWAP - 2 ATR
OVERSOLD_LOOKBACK = 36    # окно поиска минимума перепроданности (баров)
MAX_BARS_AFTER_HL = 12    # пробой должен случиться не позже чем через 12 баров после higher low
HL_BUFFER_ATR = 0.15


def atr_series(bars, period=14):
    out = []
    val = None
    for i, b in enumerate(bars):
        p = bars[i - 1]['c'] if i else b['c']
        tr = max(b['h'] - b['l'], abs(b['h'] - p), abs(b['l'] - p))
        val = tr if val is None else (val * (period - 1) + tr) / period
        out.append(val)
    return out


def rsi_series(bars, period=RSI_PERIOD):
    """RSI Уайлдера; значения None, пока не накоплено period изменений."""
    closes = [b['c'] for b in bars]
    out = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains = losses = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0.0); losses += max(-d, 0.0)
    ag, al = gains / period, losses / period
    out[period] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (period - 1) + max(d, 0.0)) / period
        al = (al * (period - 1) + max(-d, 0.0)) / period
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def rolling_vwap(bars, i, window=VWAP_WINDOW):
    seg = bars[max(0, i - window + 1):i + 1]
    vol = sum(b['v'] for b in seg)
    if vol <= 0:
        return None
    return sum((b['h'] + b['l'] + b['c']) / 3 * b['v'] for b in seg) / vol


# ---------------- профиль объёма ----------------

def volume_profile(bars, bins=BINS, value_area=VALUE_AREA):
    """Объём каждой свечи распределяется равномерно по ячейкам, которые перекрывает диапазон [low, high].
    Возвращает {'poc','val','vah','low','high','total'} или None."""
    bars = [b for b in bars if all(isfinite(b[k]) for k in ('h', 'l', 'v')) and b['v'] > 0]
    if len(bars) < 2:
        return None
    lo = min(b['l'] for b in bars)
    hi = max(b['h'] for b in bars)
    if not hi > lo:
        return None
    step = (hi - lo) / bins
    vols = [0.0] * bins
    for b in bars:
        l, h = b['l'], b['h']
        if h <= l:                                     # свеча-точка — весь объём в одну ячейку
            vols[min(bins - 1, int((l - lo) / step))] += b['v']
            continue
        i0 = min(bins - 1, int((l - lo) / step))
        i1 = min(bins - 1, int((h - lo) / step))
        for i in range(i0, i1 + 1):
            a = max(l, lo + i * step)
            z = min(h, lo + (i + 1) * step)
            if z > a:
                vols[i] += b['v'] * (z - a) / (h - l)
    total = sum(vols)
    if total <= 0:
        return None
    poc_i = max(range(bins), key=lambda i: (vols[i], -abs(i - bins / 2)))
    covered = vols[poc_i]
    lo_i = hi_i = poc_i
    while covered < value_area * total and (lo_i > 0 or hi_i < bins - 1):
        below = vols[lo_i - 1] + (vols[lo_i - 2] if lo_i > 1 else 0.0) if lo_i > 0 else -1.0
        above = vols[hi_i + 1] + (vols[hi_i + 2] if hi_i < bins - 2 else 0.0) if hi_i < bins - 1 else -1.0
        if above >= below:
            hi_i += 1; covered += vols[hi_i]
        else:
            lo_i -= 1; covered += vols[lo_i]
    return {'poc': lo + (poc_i + 0.5) * step, 'val': lo + lo_i * step, 'vah': lo + (hi_i + 1) * step,
            'low': lo, 'high': hi, 'total': total}


def profile_levels(bars):
    """Уровни POC / VAL прошлого дня и прошлой недели (календарные сутки UTC до дня сигнальной свечи)."""
    today = bars[-1]['t'] // DAY * DAY
    day = [b for b in bars if today - DAY <= b['t'] < today]
    week = [b for b in bars if today - 7 * DAY <= b['t'] < today]
    levels = []
    if len(day) >= MIN_DAY_BARS:
        p = volume_profile(day)
        if p:
            levels += [('день POC', p['poc']), ('день VAL', p['val'])]
    if len(week) >= MIN_WEEK_BARS:
        p = volume_profile(week)
        if p:
            levels += [('неделя POC', p['poc']), ('неделя VAL', p['val'])]
    return levels


def _candidate(name, symbol, bars, stop):
    b = bars[-1]
    c = b['c']
    if not (isfinite(stop) and 0 < stop < c):
        return None
    frac = (c - stop) / c
    if not (MIN_STOP_FRAC <= frac <= MAX_STOP_FRAC):
        return None
    return dict(strategy=name, symbol=symbol, source='BingX', frame='1h', side='LONG',
                signal_open_ms=b['t'], reference_close=c, stop=stop, take=c + RR * (c - stop))


def vp_support(symbol, bars):
    """Касание/прокол POC или VAL сверху, закрытие выше уровня, объём >= 1.3x, стоп под уровнем."""
    if len(bars) < 40:
        return None, 'DATA_MISSING'
    b, p = bars[-1], bars[-2]
    levels = profile_levels(bars)
    if not levels:
        return None, 'NO_PROFILE'
    vol_avg = sum(x['v'] for x in bars[-21:-1]) / 20
    if vol_avg <= 0 or b['v'] < VOL_RATIO_MIN * vol_avg:
        return None, 'CHECKED_NO_SIGNAL'
    atr = atr_series(bars[-60:])[-1]
    best = None
    for label, level in sorted(levels, key=lambda x: -x[1]):          # ближайший сверху уровень первым
        touched = b['l'] <= level * (1 + TOUCH_TOL)
        if p['c'] > level and touched and b['c'] > level:
            best = (label, level)
            break
    if not best:
        return None, 'CHECKED_NO_SIGNAL'
    label, level = best
    stop = min(level, b['l']) - ATR_STOP_BUFFER * atr
    z = _candidate('VP_SUPPORT_LONG_1H', symbol, bars, stop)
    if not z:
        return None, 'STOP_OUT_OF_RANGE_MIN_2PCT'
    z['vp_level'] = {'name': label, 'price': level}
    return z, 'CANDIDATE'


def oversold_hl_break(symbol, bars):
    """Перепроданность (RSI14 < 30 или close <= VWAP48 - 2 ATR) -> higher low -> закрытие выше максимума между ними."""
    n = len(bars)
    if n < 120:
        return None, 'DATA_MISSING'
    rsi = rsi_series(bars)
    atr = atr_series(bars)
    start = n - 1 - OVERSOLD_LOOKBACK

    def oversold(i):
        if rsi[i] is not None and rsi[i] < RSI_OVERSOLD:
            return True
        v = rolling_vwap(bars, i)
        return v is not None and bars[i]['c'] <= v - VWAP_ATR_MULT * atr[i]

    # минимум перепроданности — самый низкий low в окне, рядом с которым была перепроданность
    lows = sorted(range(start, n - 3), key=lambda i: bars[i]['l'])
    lo = next((i for i in lows if any(oversold(j) for j in range(max(0, i - 2), min(n, i + 3)))), None)
    if lo is None:
        return None, 'CHECKED_NO_SIGNAL'
    # higher low: последний фрактальный минимум (2 бара с каждой стороны) после lo, выше lo
    hl = None
    for i in range(n - 3, lo + 1, -1):
        if i < lo + 2:
            break
        lw = bars[i]['l']
        if (lw > bars[lo]['l'] and all(bars[j]['l'] > lw for j in (i - 2, i - 1, i + 1, i + 2))):
            hl = i
            break
    if hl is None or n - 1 - hl > MAX_BARS_AFTER_HL:
        return None, 'CHECKED_NO_SIGNAL'
    between = bars[lo + 1:hl]
    if not between:
        return None, 'CHECKED_NO_SIGNAL'
    swing_high = max(x['h'] for x in between)
    b = bars[-1]
    first_close_above = b['c'] > swing_high and all(x['c'] <= swing_high for x in bars[hl + 1:n - 1])
    if not first_close_above:
        return None, 'CHECKED_NO_SIGNAL'
    stop = bars[hl]['l'] - HL_BUFFER_ATR * atr[-1]
    z = _candidate('OVERSOLD_HL_BREAK_LONG_1H', symbol, bars, stop)
    if not z:
        return None, 'STOP_OUT_OF_RANGE_MIN_2PCT'
    z['oversold_evidence'] = {'oversold_low': bars[lo]['l'], 'higher_low': bars[hl]['l'], 'swing_high': swing_high}
    return z, 'CANDIDATE'


def latest(symbol, market):
    """(кандидаты, статусы) — тот же интерфейс, что у остальных пробников сканера."""
    out, status = [], {name: 'NATIVE_DATA_MISSING' for name in NAMES}
    bars = market.get((symbol, '1h'))
    if not bars:
        return out, status
    for name, fn in (('VP_SUPPORT_LONG_1H', vp_support), ('OVERSOLD_HL_BREAK_LONG_1H', oversold_hl_break)):
        try:
            z, st = fn(symbol, bars)
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            z, st = None, 'ERROR_SKIPPED'
        status[name] = st
        if z:
            out.append(z)
    return out, status
