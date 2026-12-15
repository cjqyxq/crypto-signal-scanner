"""BingX public derivatives (without keys): funding, 24h tickers, Open Interest snapshot series.
仅存储市场信息（OI/资金是公开的）；这里没有账户信息。"""
import re
import time
from math import isfinite

BASE = 'https://open-api.bingx.com/openApi/swap/v2/quote/'
TICKER_URL = BASE + 'ticker'
PREMIUM_URL = BASE + 'premiumIndex'
OI_URL = BASE + 'openInterest'
HOUR = 3_600_000
STABLES = frozenset({'USDC', 'USDT', 'TUSD', 'FDUSD', 'DAI', 'USDE', 'BUSD', 'USDD', 'PYUSD', 'EURI'})
NON_CRYPTO_RE = re.compile(r'^(NC[A-Z0-9]*USD|NCS|NCFX|NCCO)')       # TradFi 与 BingX 签订合约（黄金、股票...）


def _ok(doc):
    return isinstance(doc, dict) and str(doc.get('code', 0)) in ('0', '00000')


def parse_tickers(doc):
    """{'BTC': {'last': float, 'qv': 24h quote volume USDT}仅适用于加密货币-USDT 对。"""
    if not _ok(doc):
        raise ValueError('ticker: bad response')
    out = {}
    for r in doc.get('data') or []:
        pair = r.get('symbol', '') if isinstance(r, dict) else ''
        if not pair.endswith('-USDT'):
            continue
        sym = pair[:-5]
        if not sym or sym in STABLES or NON_CRYPTO_RE.match(sym):
            continue
        try:
            last, qv = float(r['lastPrice']), float(r['quoteVolume'])
        except (KeyError, TypeError, ValueError):
            continue
        if isfinite(last) and isfinite(qv) and last > 0 and qv >= 0:
            out[sym] = {'last': last, 'qv': qv}
    return out


def parse_funding(doc):
    """{'BTC': {'pct8h': 每8小时资金费率百分比 (按 fundingIntervalHours 归一化), 'interval': 小时数}}."""
    if not _ok(doc):
        raise ValueError('premiumIndex: bad response')
    data = doc.get('data')
    rows = [data] if isinstance(data, dict) else (data or [])
    out = {}
    for r in rows:
        pair = r.get('symbol', '') if isinstance(r, dict) else ''
        if not pair.endswith('-USDT'):
            continue
        try:
            rate = float(r['lastFundingRate'])
            interval = float(r.get('fundingIntervalHours') or 8)
        except (KeyError, TypeError, ValueError):
            continue
        if isfinite(rate) and interval > 0 and abs(rate) <= 0.1:
            out[pair[:-5]] = {'pct8h': rate * 100 * 8 / interval, 'interval': interval}
    return out


def funding_pass(side, pct8h, cfg):
    """“通过”/“失败”/“不适用”。当融资 > long_max_pct8h （和/或年度 > long_max_annualized_pct）时，LONG 失败；
    简短 - 资金<short_min_pct8h。"""
    if pct8h is None or not cfg.get('enabled', True):
        return 'NA'
    if side.upper() == 'LONG':
        if pct8h > float(cfg.get('long_max_pct8h', 0.05)):
            return 'FAIL'
        lim = cfg.get('long_max_annualized_pct')
        if lim is not None and pct8h * 3 * 365 > float(lim):
            return 'FAIL'
        return 'PASS'
    return 'FAIL' if pct8h < float(cfg.get('short_min_pct8h', 0.0)) else 'PASS'


class Feed:
    """每次启动时延迟加载代码和资金（对所有符号的一个请求）。"""

    def __init__(self, fetch):
        self.fetch = fetch
        self._t = self._f = None
        self.errors = []

    def tickers(self):
        if self._t is None:
            try:
                self._t = parse_tickers(self.fetch(TICKER_URL))
            except Exception as e:
                self._t = {}
                self.errors.append('ticker:' + type(e).__name__)
        return self._t

    def funding(self):
        if self._f is None:
            try:
                self._f = parse_funding(self.fetch(PREMIUM_URL))
            except Exception as e:
                self._f = {}
                self.errors.append('funding:' + type(e).__name__)
        return self._f


# ---------- OI系列(state.oi_series) ----------

def sample_oi(state, symbols, now_ms, fetch, sleep=time.sleep, pace_s=1.0, keep_hours=40):
    """状态 ['oi_series'][sym] = [[t_ms, 基础币中的 OI], ...] 中符号的 OI 快照；返回成功次数。"""
    store = state.setdefault('oi_series', {})
    ok, errors = 0, []
    for i, sym in enumerate(symbols):
        if i:
            sleep(pace_s)
        try:
            doc = fetch(OI_URL, {'symbol': sym + '-USDT'})
            if not _ok(doc):
                raise ValueError('bad response')
            d = doc['data']
            oi, ts = float(d['openInterest']), int(d['time'])
            if not (isfinite(oi) and oi > 0) or abs(now_ms - ts) > 10 * 60_000:
                raise ValueError('stale')
        except Exception as e:
            errors.append(f'{sym}:{type(e).__name__}')
            continue
        rows = store.setdefault(sym, [])
        if not rows or ts > rows[-1][0]:
            rows.append([ts, oi])
        store[sym] = [r for r in rows if r[0] >= now_ms - keep_hours * HOUR][-200:]
        ok += 1
    state['oi_series_info'] = {'last_ms': now_ms, 'ok': ok, 'errors': errors[:5]}
    return ok


def oi_at(rows, t_ms, tol_ms):
    """tol_ms 内最接近 t_ms 的快照（否则为 None）。"""
    best = min(rows or [], key=lambda r: abs(r[0] - t_ms), default=None)
    return best[1] if best and abs(best[0] - t_ms) <= tol_ms else None
