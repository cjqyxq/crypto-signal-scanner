"""Публичные производные данные BingX (без ключей): funding, тикеры 24h, ряд снимков Open Interest.
Хранится только рыночная информация (OI/funding публичны); данных счёта здесь нет."""
import re
import time
from math import isfinite

BASE = 'https://open-api.bingx.com/openApi/swap/v2/quote/'
TICKER_URL = BASE + 'ticker'
PREMIUM_URL = BASE + 'premiumIndex'
OI_URL = BASE + 'openInterest'
HOUR = 3_600_000
STABLES = frozenset({'USDC', 'USDT', 'TUSD', 'FDUSD', 'DAI', 'USDE', 'BUSD', 'USDD', 'PYUSD', 'EURI'})
NON_CRYPTO_RE = re.compile(r'^(NC[A-Z0-9]*USD|NCS|NCFX|NCCO)')       # TradFi-контракты BingX (золото, акции...)


def _ok(doc):
    return isinstance(doc, dict) and str(doc.get('code', 0)) in ('0', '00000')


def parse_tickers(doc):
    """{'BTC': {'last': float, 'qv': 24h quote volume USDT}} только для крипто-USDT пар."""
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
    """{'BTC': {'pct8h': ставка в % за 8ч (нормализована по fundingIntervalHours), 'interval': часы}}."""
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
    """'PASS' / 'FAIL' / 'NA'. LONG не проходит при funding > long_max_pct8h (и/или годовых > long_max_annualized_pct);
    SHORT — при funding < short_min_pct8h."""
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
    """Ленивая загрузка тикеров и funding за запуск (по одному запросу на все символы)."""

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


# ---------- ряд OI (state.oi_series) ----------

def sample_oi(state, symbols, now_ms, fetch, sleep=time.sleep, pace_s=1.0, keep_hours=40):
    """Снимок OI по символам в state['oi_series'][sym] = [[t_ms, OI в базовой монете], ...]; возвращает число успехов."""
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
    """Ближайший к t_ms снимок в пределах tol_ms (иначе None)."""
    best = min(rows or [], key=lambda r: abs(r[0] - t_ms), default=None)
    return best[1] if best and abs(best[0] - t_ms) <= tol_ms else None
