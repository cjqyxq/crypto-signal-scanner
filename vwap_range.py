"""VWAP_RANGE_REV_1H - “返回侧边栏中的 VWAP”，仅纸质（不会转到 Telegram，不会实时发生）。与 ROLLING_VWAP_REV_SHORT_15M 不同。

1 小时收盘柱、双方、宽宇宙的规则（所有 BingX USDT 永续合约的交易额 >= min_quote_volume_usd）：
* VWAP - 最后 12 个柱的成交量加权平均典型价格 (H+L+C)/3（包括 信号).
  σ — 相同 12 个柱的成交量加权标准差（典型价格 − VWAP）：sqrt(Σ v·(tp−VWAP)² / Σ v)。
* 平坦：72 个柱的考夫曼效率系数 < 0.10： |close_now − close_72_ago| /Σ|Δclose|。
* 入场：收盘 > VWAP + 1σ → 短线；收盘价 < VWAP − 1σ → 做多；关闭时 信号 巴拉（杂志） 入场 到下一个柱的开盘价）。
  每个交易品种一个未平仓头寸（当同一形态和交易品种上存在未平仓/挂单仓位时，日志不会记录重复）。
* 止盈= 目前的 VWAP 入场 （固定，不可转让）。 止损 = 入场 ∓ 1.5 × |入场 − 止盈|从对面
  （风险为目标距离 1.5，奖励为 0.667R）。最低规则 止损 2% 不适用；注释stop_below_live_min被写入。
*最多保持 48 条 1 小时然后 出场 按时间。
* 假设注释（不遮挡纸张-入场): will_block_regime / will_block_shock - 他们会决定什么 过滤 BTC.
佣金和滑点与其他纸质模型相同（paper_journal FEE/SLIP）。"""
import time
from concurrent.futures import ThreadPoolExecutor
from math import isfinite, sqrt

from deriv_data import NON_CRYPTO_RE, STABLES, _ok
from pump_fade import parse_klines

NAME = 'VWAP_RANGE_REV_1H'
H1 = 3_600_000
KLINE = 'https://open-api.bingx.com/openApi/swap/v3/quote/klines'
TICKER = 'https://open-api.bingx.com/openApi/swap/v2/quote/ticker'
DEFAULT = {'enabled': True, 'vwap_bars': 12, 'sigma_mult': 1.0, 'er_bars': 72, 'er_max': 0.10, 'stop_mult': 1.5,
           'min_quote_volume_usd': 300000, 'max_symbols': 400, 'workers': 6, 'pace_s': 0.05, 'time_budget_s': 60,
           'live_min_stop_pct': 2.0, 'min_stop_pct': 0.05, 'max_stop_pct': 25.0}


def universe(raw_doc, cfg):
    """所有交易额 >= 阈值的加密货币 USDT 永续合约（不切断前 N 个），按交易额降序排列。"""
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
            qv = float(r['quoteVolume'])
        except (KeyError, TypeError, ValueError):
            continue
        if qv >= float(cfg.get('min_quote_volume_usd', 300000)):
            out.append((qv, sym))
    out.sort(reverse=True)
    return [s for _, s in out]


def vwap_sigma(bars, n):
    """最后 n 个柱的 (VWAP, σ)； σ 是成交量加权标准差（典型价格 - VWAP）。如果没有足够的数据，则不会。"""
    seg = bars[-n:]
    if len(seg) < n:
        return None
    tp = [(b['h'] + b['l'] + b['c']) / 3 for b in seg]
    vol = [max(b['v'], 0.0) for b in seg]
    sv = sum(vol)
    if sv <= 0:
        vol = [1.0] * n
        sv = float(n)
    vw = sum(t * v for t, v in zip(tp, vol)) / sv
    var = sum(v * (t - vw) ** 2 for t, v in zip(tp, vol)) / sv
    return vw, sqrt(max(var, 0.0))


def efficiency_ratio(bars, n):
    """ER 考夫曼： |close_now − close_n_ago| /Σ|Δclose|对于 n 条。如果没有足够的数据，则不会。"""
    if len(bars) < n + 1:
        return None
    closes = [b['c'] for b in bars[-(n + 1):]]
    denom = sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes)))
    if denom <= 0:
        return 0.0
    return abs(closes[-1] - closes[0]) / denom


def candidate(symbol, bars, cfg=None):
    """->（候选人 | 无，状态）。酒吧 — 关闭 1h-K线 上升。"""
    c = dict(DEFAULT, **(cfg or {}))
    need = max(int(c['er_bars']) + 1, int(c['vwap_bars']))
    if len(bars) < need:
        return None, 'DATA_MISSING'
    er = efficiency_ratio(bars, int(c['er_bars']))
    if er is None or er >= float(c['er_max']):
        return None, 'NOT_FLAT'
    vs = vwap_sigma(bars, int(c['vwap_bars']))
    if vs is None or vs[1] <= 0:
        return None, 'NO_SIGMA'
    vw, sd = vs
    b = bars[-1]
    k = float(c['sigma_mult'])
    if b['c'] > vw + k * sd:
        side = 'SHORT'
    elif b['c'] < vw - k * sd:
        side = 'LONG'
    else:
        return None, 'INSIDE_BANDS'
    px = b['c']
    tp = vw
    dist = abs(px - tp)
    if (side == 'SHORT' and tp >= px) or (side == 'LONG' and tp <= px):
        return None, 'TARGET_INVALID'
    stop = px + float(c['stop_mult']) * dist if side == 'SHORT' else px - float(c['stop_mult']) * dist
    sp = abs(stop - px) / px * 100
    if stop <= 0 or not (float(c['min_stop_pct']) <= sp <= float(c['max_stop_pct'])):
        return None, 'STOP_OUT_OF_RANGE'
    z = dict(strategy=NAME, symbol=symbol, source='BingX', frame='1h', side=side, signal_open_ms=b['t'],
             reference_close=px, stop=stop, take=tp, fixed_take=True,
             vwap_entry=vw, sigma=sd, deviation_sigma=round((px - vw) / sd, 3), er72=round(er, 4),
             stop_pct_actual=round(sp, 3), reward_r=round(1 / float(c['stop_mult']), 4),
             stop_below_live_min=sp < float(c['live_min_stop_pct']))
    return z, 'CANDIDATE'


def scan(state, now_ms, cfg, fetch, sleep=time.sleep):
    """->（候选人名单，信息）。从不抛出异常。"""
    c = dict(DEFAULT, **(cfg or {}))
    info = {'universe': 0, 'checked': 0, 'candidates': 0, 'errors': [], 'status': 'OK', 'by_status': {}}
    if not c.get('enabled', True):
        info['status'] = 'DISABLED'
        return [], info
    try:
        syms = universe(fetch(TICKER, {}), c)[:int(c['max_symbols'])]
    except Exception as e:
        info['status'] = 'TICKER_ERROR_' + type(e).__name__
        return [], info
    info['universe'] = len(syms)
    t0 = time.time()
    limit = int(c['er_bars']) + 6

    def one(sym):
        sleep(float(c['pace_s']))
        return sym, parse_klines(fetch(KLINE, {'symbol': sym + '-USDT', 'interval': '1h', 'limit': limit}), now_ms, H1)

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
            z, status = candidate(sym, bars, c)
        except Exception as e:
            status = 'ERROR_' + type(e).__name__
            z = None
        info['by_status'][status] = info['by_status'].get(status, 0) + 1
        if z:
            out.append(z)
    info['candidates'] = len(out)
    info['seconds'] = round(time.time() - t0, 1)
    return out, info
