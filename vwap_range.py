"""VWAP_RANGE_REV_1H — «Возврат к VWAP в боковике», ТОЛЬКО paper (в Telegram не уходит, live не бывает). Отличается от ROLLING_VWAP_REV_SHORT_15M.

Правила на закрытых 1h-барах, обе стороны, широкая вселенная (все USDT-перпетуалы BingX с оборотом >= min_quote_volume_usd):
* VWAP — средневзвешенная по объёму типичная цена (H+L+C)/3 за последние 12 баров (включая сигнальный).
  σ — ОБЪЁМНО-ВЗВЕШЕННОЕ стандартное отклонение (типичная цена − VWAP) по тем же 12 барам: sqrt(Σ v·(tp−VWAP)² / Σ v).
* Флэт: коэффициент эффективности Кауфмана за 72 бара < 0.10: |close_now − close_72_ago| / Σ|Δclose|.
* Вход: close > VWAP + 1σ → SHORT; close < VWAP − 1σ → LONG; по закрытию сигнального бара (журнал входит по open следующего бара).
  Одна открытая позиция на символ (журнал не регистрирует повтор, пока есть открытая/ожидающая по той же модели и символу).
* Тейк = VWAP на момент входа (фиксированный, не переносится). Стоп = вход ∓ 1.5 × |вход − тейк| с противоположной стороны
  (риск 1.5 расстояния до цели, награда 0.667R). Правило минимального стопа 2% НЕ применяется; пишется аннотация stop_below_live_min.
* Максимум удержания 48 баров 1h, затем выход по времени.
* Аннотации what-if (не блокируют paper-вход): would_block_regime / would_block_shock — что решили бы фильтры BTC.
Комиссии и проскальзывание — как у остальных бумажных моделей (paper_journal FEE/SLIP)."""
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
    """Все крипто-USDT перпетуалы с оборотом >= порога (без отсечения топ-N), по убыванию оборота."""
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
    """(VWAP, σ) по последним n барам; σ — объёмно-взвешенное СКО (типичная цена − VWAP). None, если данных мало."""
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
    """ER Кауфмана: |close_now − close_n_ago| / Σ|Δclose| за n баров. None, если данных мало."""
    if len(bars) < n + 1:
        return None
    closes = [b['c'] for b in bars[-(n + 1):]]
    denom = sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes)))
    if denom <= 0:
        return 0.0
    return abs(closes[-1] - closes[0]) / denom


def candidate(symbol, bars, cfg=None):
    """-> (кандидат | None, статус). bars — закрытые 1h-свечи по возрастанию."""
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
    """-> (список кандидатов, info). Никогда не бросает исключений."""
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
