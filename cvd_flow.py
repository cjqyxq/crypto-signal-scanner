"""CVD（累积交易量增量）- PROXY 订单流程，仅限纸质。这不是真正的足迹。

来源（公开，无密钥）：klines Binance 与接受者购买量字段（索引 9）：
delta K线 = 2 * takerBuyBase - 交易量（市场购买量减去市场销售量，以币为单位）。
托管订单：币安USDT-M期货（fapi.binance.com），然后公开现货镜像
(data-api.binance.vision) - 如果 futures 主机对 IP 运行器关闭 (HTTP 451)。
BingX 公开交易 (/quote/trades) 仅显示最后约 1000 笔交易（大币为分钟），
因此，4-24小时窗口不能建立在它们之上——它们没有被使用。

限制：这些是 Binance 卷，而不是 BingX；里面没有价格/水平 K线 （不是足迹，不是价格增量）；
没有币安上没有的币（许多小山寨币） - CVD 不适用于它们，并且 信号 只是没有标记。
"""
import json
import time

import cvd_trades
import urllib.parse
import urllib.request
from math import isfinite

HOSTS = ('https://fapi.binance.com/fapi/v1/klines', 'https://data-api.binance.vision/api/v3/klines')
FRAME_MS = {'15m': 900_000, '30m': 1_800_000, '1h': 3_600_000, '4h': 14_400_000}
NAME = 'CVD_DIVERGENCE_REV_1H'
RR = 2.0
MIN_STOP_FRAC, MAX_STOP_FRAC = 0.02, 0.20
PIVOT_K = 2          # K线 — 如果其极值严格高于/低于每侧 k 个邻居，则摆动
PIVOT_LOOKBACK = 36  # 我们正在寻找最后 36 个柱的波动
MAX_PIVOT_AGE = 12   # 新秋千不超过 12 小节
MIN_CVD_GAP = 0.3    # 波动之间的 CVD 差异 >= 0.3 平均柱交易量
STOP_ATR = 0.15


def parse_klines(arr):
    out = []
    for x in arr:
        try:
            r = {'t': int(x[0]), 'c': float(x[4]), 'v': float(x[5]), 'tb': float(x[9])}
        except (IndexError, TypeError, ValueError):
            continue
        if isfinite(r['c']) and isfinite(r['v']) and isfinite(r['tb']) and r['v'] >= 0:
            out.append(r)
    return sorted(out, key=lambda r: r['t'])


def http_klines(host, symbol, frame, limit, timeout):
    params = {'symbol': f'{symbol}USDT', 'interval': frame, 'limit': limit}
    req = urllib.request.Request(host + '?' + urllib.parse.urlencode(params),
                                 headers={'User-Agent': 'WealthScanner/0.1 public-market-data'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


class Provider:
    """一次启动的 Taker 数据缓存、请求限制和“自动”：连续 3 次失败后未成功，CVD 被禁用。"""

    def __init__(self, cfg, fetch=None, clock=time.monotonic):
        self.cfg = cfg
        self.fetch = fetch or http_klines
        self.clock = clock
        self.t0 = clock()
        self.cache = {}
        self.fetches = self.ok = 0
        self.errors = []
        self.source = None
        self.consec_fail = 0
        self.disabled = not cfg.get('enabled', True)
        self.flow = cvd_trades.FlowFeed(cfg)
        self.dead_hosts = set()                       # 主机被 IP (451/403) 关闭 - 我们不会重复此启动

    def get(self, symbol, frame):
        """列表 {'t','c','v','tb'} closed and open K线 or None (no data - silently skip)."""
        key = (symbol, frame)
        if key in self.cache:
            return self.cache[key]
        if (self.disabled or self.fetches >= int(self.cfg.get('max_fetches_per_run', 40))
                or self.clock() - self.t0 > float(self.cfg.get('time_budget_s', 60))):
            return None
        self.fetches += 1
        rows = None
        for host in HOSTS:
            if host in self.dead_hosts:
                continue
            try:
                rows = parse_klines(self.fetch(host, symbol, frame, int(self.cfg.get('bars', 200)),
                                               float(self.cfg.get('timeout_s', 8))))
                if len(rows) >= 30:
                    self.source = self.source or ('binance_futures' if 'fapi' in host else 'binance_spot_mirror')
                    break
                rows = None
            except Exception as e:  # network/451/400（没有这样的符号）-尝试下一个主机
                if getattr(e, 'code', None) in (451, 403):
                    self.dead_hosts.add(host)
                if len(self.errors) < 8:
                    self.errors.append(f'{symbol}:{frame}:{host.split("/")[2]}:{type(e).__name__}:{str(e)[:60]}')
        if rows:
            self.ok += 1
            self.consec_fail = 0
        else:
            self.consec_fail += 1
            if self.ok == 0 and self.consec_fail >= 3:
                self.disabled = True
        self.cache[key] = rows
        return rows

    def summary(self):
        return {'enabled': not self.disabled, 'fetches': self.fetches, 'ok': self.ok, 'source': self.source,
                'errors': self.errors, 'trades': self.flow.summary()}


def metrics(rows, anchor_t, frame, window_hours, cfg):
    """cvd_slope = 每个窗口的 Δ CVD / 窗口体积 (−1..1)； price_chg_pct; divergence BEARISH/BULLISH/NONE."""
    step = FRAME_MS[frame]
    w = max(2, int(window_hours * 3_600_000 / step))
    idx = next((i for i in range(len(rows) - 1, -1, -1) if rows[i]['t'] == anchor_t), None)
    if idx is None or idx < w:
        return None
    seg = rows[idx - w + 1: idx + 1]
    if any(b['t'] - a['t'] != step for a, b in zip(seg, seg[1:])) or rows[idx - w]['c'] <= 0:
        return None
    vol = sum(r['v'] for r in seg)
    if vol <= 0:
        return None
    slope = sum(2 * r['tb'] - r['v'] for r in seg) / vol
    chg = (rows[idx]['c'] / rows[idx - w]['c'] - 1) * 100
    mv, ms = float(cfg.get('min_price_move_pct', 0.3)), float(cfg.get('min_slope', 0.03))
    div = 'BEARISH' if (chg >= mv and slope <= -ms) else ('BULLISH' if (chg <= -mv and slope >= ms) else 'NONE')
    return {'cvd_slope': round(slope, 4), 'price_chg_pct': round(chg, 3), 'cvd_div': div}


def agreement(side, slope):
    """“同意”- CVD 支持交易，“不同意”- 反对，“NA”- 无数据。"""
    if slope is None:
        return 'NA'
    side = side.upper()
    return 'AGREE' if (side == 'LONG' and slope > 0) or (side == 'SHORT' and slope < 0) else 'DISAGREE'


def window_delta(rows, anchor_t, hours, frame='1h'):
    """小时前“小时”的增量总和（2*takerBuy - vol） K线 包括anchor_t； (delta, volume) or None."""
    step = FRAME_MS[frame]
    w = int(hours * 3_600_000 / step)
    idx = next((i for i in range(len(rows) - 1, -1, -1) if rows[i]['t'] == anchor_t), None)
    if idx is None or idx + 1 < w:
        return None
    seg = rows[idx - w + 1: idx + 1]
    vol = sum(r['v'] for r in seg)
    return (sum(2 * r['tb'] - r['v'] for r in seg), vol) if vol > 0 else None


def _dir(delta, vol, min_ratio=0.02):
    r = delta / vol
    return 'UP' if r >= min_ratio else ('DOWN' if r <= -min_ratio else 'FLAT')


def agree_dir(side, d):
    if d in (None, 'FLAT'):
        return 'NA'
    return 'AGREE' if (side.upper() == 'LONG') == (d == 'UP') else 'DISAGREE'


def annotate_scales(provider, row, cfg):
    """每小时 CVD：4 小时和 24 小时（k线接受者买入 1 小时）+ 短期流量 30-60 分钟（真实 aggTrades）。只是笔记。"""
    out = {}
    rows = provider.get(row['symbol'], '1h')
    if rows:
        anchor = (row['signal_open_ms'] // 3_600_000) * 3_600_000
        for hrs in (4, 24):
            w = window_delta(rows, anchor, hrs)
            if w:
                out[f'cvd{hrs}h_dir'] = _dir(*w)
        if 'cvd4h_dir' in out:
            out['cvd4h_agree'] = agree_dir(row['side'], out['cvd4h_dir'])
    if cfg.get('short_flow', True) and provider is not None and getattr(provider, 'flow', None) is not None:
        # short-term flow only makes sense for "fresh" 信号 (last ~2 hours)
        if abs(time.time() * 1000 - row['signal_open_ms']) <= 3 * 3_600_000:
            res = provider.flow.window(row['symbol'], int(time.time() * 1000), int(cfg.get('short_minutes', 60)))
            d = cvd_trades.flag(res)
            if d:
                out.update(cvd1h_dir=d, cvd1h_agree=agree_dir(row['side'], d), cvd1h_src=res['src'], cvd1h_cov=res['cov_min'])
    return out


def annotate(provider, row, cfg):
    """马克 信号 用于期刊/统计； {} if there is no data. NEVER blocks 信号."""
    if provider is None:
        return {}
    frame = row.get('frame') if row.get('frame') in ('15m', '1h') else '1h'
    out = {}
    try:
        out.update(annotate_scales(provider, row, cfg))
    except Exception:
        pass
    rows = provider.get(row['symbol'], frame)
    m = metrics(rows, row['signal_open_ms'], frame, float(cfg.get('window_hours', 12)), cfg) if rows else None
    if m:
        out.update(m, cvd_agree=agreement(row['side'], m['cvd_slope']), cvd_frame=frame)
    return out


# ----------纸模型CVD_DIVERGENCE_REV_1H（双面）----------

def _atr(bars, n=14):
    val = None
    for i, b in enumerate(bars):
        prev = bars[i - 1]['c'] if i else b['c']
        tr = max(b['h'] - b['l'], abs(b['h'] - prev), abs(b['l'] - prev))
        val = tr if val is None else (val * (n - 1) + tr) / n
    return val


def _pivots(bars, kind):
    out, n = [], len(bars)
    lo = max(PIVOT_K, n - PIVOT_LOOKBACK)
    for i in range(lo, n - PIVOT_K):
        key = 'l' if kind == 'low' else 'h'
        nb = [bars[j][key] for j in range(i - PIVOT_K, i + PIVOT_K + 1) if j != i]
        if (kind == 'low' and bars[i][key] < min(nb)) or (kind == 'high' and bars[i][key] > max(nb)):
            out.append(i)
    return out


def divergence_signal(symbol, bars, cvd_rows):
    """Last closed 1h bar = 信号。 Returns (candidate|None, status)."""
    if len(bars) < 60 or not cvd_rows:
        return None, 'DATA_MISSING'
    by_t = {r['t']: r for r in cvd_rows}
    tail = bars[-60:]
    if any(b['t'] not in by_t for b in tail):
        return None, 'CVD_DATA_MISSING'
    cum, run = {}, 0.0
    for r in cvd_rows:
        run += 2 * r['tb'] - r['v']
        cum[r['t']] = run
    avg_v = sum(b['v'] for b in tail[-21:-1]) / 20
    if avg_v <= 0:
        return None, 'DATA_MISSING'
    b, prev = bars[-1], bars[-2]
    n = len(bars)
    atr = _atr(bars[-60:])
    for side, kind in (('LONG', 'low'), ('SHORT', 'high')):
        piv = _pivots(bars, kind)
        if len(piv) < 2:
            continue
        p1, p2 = piv[-2], piv[-1]
        if n - 1 - p2 > MAX_PIVOT_AGE:
            continue
        c1, c2 = cum[bars[p1]['t']], cum[bars[p2]['t']]
        if side == 'LONG':
            new_extreme = bars[p2]['l'] < bars[p1]['l'] * 0.999
            cvd_diverge = c2 - c1 >= MIN_CVD_GAP * avg_v           # price lower, CVD higher
            level = max(x['h'] for x in bars[p2 + 1:n - 1]) if p2 + 1 < n - 1 else None
            confirm = level is not None and b['c'] > level and prev['c'] <= level and b['c'] > b['o']
            stop = bars[p2]['l'] - STOP_ATR * atr
            ok_stop = 0 < stop < b['c']
        else:
            new_extreme = bars[p2]['h'] > bars[p1]['h'] * 1.001
            cvd_diverge = c1 - c2 >= MIN_CVD_GAP * avg_v           # price is higher, CVD is lower
            level = min(x['l'] for x in bars[p2 + 1:n - 1]) if p2 + 1 < n - 1 else None
            confirm = level is not None and b['c'] < level and prev['c'] >= level and b['c'] < b['o']
            stop = bars[p2]['h'] + STOP_ATR * atr
            ok_stop = stop > b['c'] > 0
        if not (new_extreme and cvd_diverge and confirm):
            continue
        frac = abs(b['c'] - stop) / b['c']
        if not (ok_stop and MIN_STOP_FRAC <= frac <= MAX_STOP_FRAC):
            return None, 'STOP_OUT_OF_RANGE_MIN_2PCT'
        take = b['c'] + RR * (b['c'] - stop)
        return dict(strategy=NAME, symbol=symbol, source='BingX', frame='1h', side=side, signal_open_ms=b['t'],
                    reference_close=b['c'], stop=stop, take=take,
                    cvd_evidence={'swing1': bars[p1]['t'], 'swing2': bars[p2]['t'],
                                  'cvd1': round(c1, 4), 'cvd2': round(c2, 4)}), 'CANDIDATE'
    return None, 'CHECKED_NO_SIGNAL'


def latest(symbol, market, provider):
    """(candidates, statuses) - the interface is the same as other probes.无 CVD 数据 -> 无错误地通过。"""
    status = {NAME: 'NATIVE_DATA_MISSING'}
    bars = market.get((symbol, '1h'))
    if not bars or provider is None:
        return [], status
    rows = provider.get(symbol, '1h')
    if not rows:
        status[NAME] = 'CVD_UNAVAILABLE'
        return [], status
    try:
        z, st = divergence_signal(symbol, bars, rows)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        z, st = None, 'ERROR_SKIPPED'
    status[NAME] = st
    return ([z] if z else []), status
