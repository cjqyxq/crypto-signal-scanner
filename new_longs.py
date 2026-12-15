"""两个新 多单(LONG)-models，仅限 PAPER（不发送到 Telegram，请参阅 settings.json -> paper_only_models）。

VP_SUPPORT_LONG_1H — 从前一天和上周的 POC/VAL 交易量曲线反弹。
OVERSOLD_HL_BREAK_LONG_1H — 超卖 -> 低点更高 -> 收盘价高于它们之间的最后一个局部高点。

仅使用封闭的本机 K线 BingX 1 小时（最新 K线 数组= 信号，关闭）。
没有认股权证；候选人像其他模型一样在纸质期刊上注册
(入场 ——打开下一个 K线, 止盈 根据其 2:1 策略重新计算 paper_journal）。
"""
from math import isfinite

HOUR = 3_600_000
DAY = 24 * HOUR
NAMES = ('VP_SUPPORT_LONG_1H', 'OVERSOLD_HL_BREAK_LONG_1H')

BINS = 48                 # 配置文件价格单元格数量
VALUE_AREA = 0.70         # 价值领域的销量份额
VOL_RATIO_MIN = 1.3       # 体积 信号 K线 >= 1.3 x 20 条平均值
TOUCH_TOL = 0.001         # “触摸”级别：低 <= 级别 * (1 + 0.1%)
ATR_STOP_BUFFER = 0.15    # 止损 低于水平 0.15 ATR
MIN_STOP_FRAC = 0.02      # 止损不低于价格的2% 信号
MAX_STOP_FRAC = 0.20
RR = 2.0
MIN_DAY_BARS = 20         # 从前一天 24 小时开始
MIN_WEEK_BARS = 120       # 过去 7 天内 168 小时中

RSI_PERIOD = 14
RSI_OVERSOLD = 30.0
VWAP_WINDOW = 48          # VWAP 滚动 48 小时
VWAP_ATR_MULT = 2.0       # close <= VWAP - 2 ATR
OVERSOLD_LOOKBACK = 36    # 超卖最小值的搜索窗口（柱）
MAX_BARS_AFTER_HL = 12    # 突破必须在最高低点之后 12 根柱内发生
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
    """维尔德的 RSI；直到变化期累积起来之后才会出现这种情况。"""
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


# ---------------- 体积分布 ----------------

def volume_profile(bars, bins=BINS, value_area=VALUE_AREA):
    """各体积 K线 均匀分布在与[低、高]范围重叠的单元格中。
    退货 {'poc','val','vah','low','high','total'} 或无。"""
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
        if h <= l:                                     # K线-point - 一个单元格中的整个体积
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
    """最后一天和上周（日历日 UTC 至当天）的 POC/VAL 水平 信号 K线)."""
    today = bars[-1]['t'] // DAY * DAY
    day = [b for b in bars if today - DAY <= b['t'] < today]
    week = [b for b in bars if today - 7 * DAY <= b['t'] < today]
    levels = []
    if len(day) >= MIN_DAY_BARS:
        p = volume_profile(day)
        if p:
            levels += [('概念验证日', p['poc']), ('天值', p['val'])]
    if len(week) >= MIN_WEEK_BARS:
        p = volume_profile(week)
        if p:
            levels += [('概念验证周', p['poc']), ('周值', p['val'])]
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
    """从上方接触/刺穿 POC 或 VAL，收盘价高于水平，成交量 >= 1.3x， 止损 低于水平。"""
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
    for label, level in sorted(levels, key=lambda x: -x[1]):          # 最接近顶部的级别是第一个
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
    """超卖（RSI14 < 30 或收盘价 <= VWAP48 - 2 ATR）-> 低点更高 -> 收盘价高于中间高点。"""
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

    # 超卖最小值 - 超卖窗口旁边的最低低点
    lows = sorted(range(start, n - 3), key=lambda i: bars[i]['l'])
    lo = next((i for i in lows if any(oversold(j) for j in range(max(0, i - 2), min(n, i + 3)))), None)
    if lo is None:
        return None, 'CHECKED_NO_SIGNAL'
    # 较高低点：lo 之后、高于 lo 的最后一个分形低点（每侧 2 个柱）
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
    """（候选者、状态）- 与其他扫描仪探针相同的界面。"""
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
