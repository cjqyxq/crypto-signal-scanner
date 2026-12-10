"""CVD (cumulative volume delta) — ПРОКСИ ордерфлоу, только paper. Это не настоящий footprint.

Источник (публичный, без ключей): klines Binance с полем taker-buy volume (индекс 9):
delta свечи = 2 * takerBuyBase - volume (покупки по рынку минус продажи по рынку, в монетах).
Порядок хостов: Binance USDT-M futures (fapi.binance.com), затем публичное зеркало спота
(data-api.binance.vision) — на случай, если фьючерсный хост закрыт для IP раннера (HTTP 451).
BingX public trades (/quote/trades) отдают только последние ~1000 сделок (минуты для крупных монет),
поэтому окна 4–24 часа по ним не построить — не используются.

Ограничения: это объёмы Binance, а не BingX; нет цен/уровней внутри свечи (не footprint, не дельта по ценам);
монет, которых нет на Binance (многие мелкие альты), нет — для них CVD недоступен и сигнал просто без пометки.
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
PIVOT_K = 2          # свеча — свинг, если её экстремум строго выше/ниже k соседей с каждой стороны
PIVOT_LOOKBACK = 36  # свинги ищем в последних 36 барах
MAX_PIVOT_AGE = 12   # новый свинг не старше 12 баров
MIN_CVD_GAP = 0.3    # расхождение CVD между свингами >= 0.3 среднего объёма бара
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
    """Кэш taker-данных на один запуск, лимит запросов и «автомат»: после 3 неудач подряд без успехов CVD отключается."""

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
        self.dead_hosts = set()                       # хосты, закрытые по IP (451/403) — в этом запуске не повторяем

    def get(self, symbol, frame):
        """Список {'t','c','v','tb'} закрытых и открытых свечей либо None (данных нет — молча пропускаем)."""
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
            except Exception as e:  # сеть/451/400 (нет такого символа) — пробуем следующий хост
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
    """cvd_slope = Δ CVD за окно / объём окна (−1..1); price_chg_pct; divergence BEARISH/BULLISH/NONE."""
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
    """'AGREE' — CVD в сторону сделки, 'DISAGREE' — против, 'NA' — нет данных."""
    if slope is None:
        return 'NA'
    side = side.upper()
    return 'AGREE' if (side == 'LONG' and slope > 0) or (side == 'SHORT' and slope < 0) else 'DISAGREE'


def window_delta(rows, anchor_t, hours, frame='1h'):
    """Сумма дельт (2*takerBuy - vol) за `hours` часов до свечи anchor_t включительно; (delta, volume) либо None."""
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
    """Часовые CVD: 4ч и 24ч (klines taker-buy 1h) + краткосрочный поток 30–60 мин (реальные aggTrades). Только пометки."""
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
        # краткосрочный поток имеет смысл только для «свежего» сигнала (последние ~2 часа)
        if abs(time.time() * 1000 - row['signal_open_ms']) <= 3 * 3_600_000:
            res = provider.flow.window(row['symbol'], int(time.time() * 1000), int(cfg.get('short_minutes', 60)))
            d = cvd_trades.flag(res)
            if d:
                out.update(cvd1h_dir=d, cvd1h_agree=agree_dir(row['side'], d), cvd1h_src=res['src'], cvd1h_cov=res['cov_min'])
    return out


def annotate(provider, row, cfg):
    """Пометка сигнала для журнала/статистики; {} если данных нет. НИКОГДА не блокирует сигнал."""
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


# ---------- paper-модель CVD_DIVERGENCE_REV_1H (обе стороны) ----------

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
    """Последний закрытый 1h-бар = сигнальный. Возвращает (кандидат|None, статус)."""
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
            cvd_diverge = c2 - c1 >= MIN_CVD_GAP * avg_v           # цена ниже, CVD выше
            level = max(x['h'] for x in bars[p2 + 1:n - 1]) if p2 + 1 < n - 1 else None
            confirm = level is not None and b['c'] > level and prev['c'] <= level and b['c'] > b['o']
            stop = bars[p2]['l'] - STOP_ATR * atr
            ok_stop = 0 < stop < b['c']
        else:
            new_extreme = bars[p2]['h'] > bars[p1]['h'] * 1.001
            cvd_diverge = c1 - c2 >= MIN_CVD_GAP * avg_v           # цена выше, CVD ниже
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
    """(кандидаты, статусы) — интерфейс как у остальных пробников. Нет данных CVD -> пропуск без ошибки."""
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
