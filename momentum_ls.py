"""MOMENTUM_LS_PORTFOLIO — бумажный лонг/шорт-портфель кросс-секционного моментума (только paper, в Telegram не шлётся,
слоты/бюджет live-сигналов не использует).

Каждые rebalance_days суток (в 00:00 UTC-границе, первая проверка после неё) берётся широкая вселенная (ВСЕ USDT-перпетуалы BingX
с 24h quote volume не ниже низкого порога min_quote_volume_usd, без отсечения «топ-N»; TradFi/стейблы исключены), считается score = среднее доходностей за
14/28/56 дней (дневные закрытые свечи, последний skip_days пропускается), long топ-5, short низ-5, равные веса.
Учитываются комиссии 0.05% с каждой стороны сделки и funding (если публичный funding доступен).
В state хранятся только рыночные данные (цены входа, виртуальный капитал); данных счёта нет.
Тяжёлая загрузка дневных свечей — только в день ребаланса, иначе один запрос тикеров за запуск."""
import time
from math import isfinite

DAY = 86_400_000
HOUR = 3_600_000
NAME = 'MOMENTUM_LS_PORTFOLIO'
KLINE_URL = 'https://open-api.bingx.com/openApi/swap/v3/quote/klines'


def parse_daily(doc, today0_ms):
    """Дневные закрытые свечи (по возрастанию), без текущей недозакрытой."""
    if not isinstance(doc, dict) or str(doc.get('code', 0)) not in ('0', '00000'):
        raise ValueError('klines: bad response')
    out = {}
    for r in doc.get('data') or []:
        try:
            t, c = int(r['time']), float(r['close'])
        except (KeyError, TypeError, ValueError):
            continue
        if t < today0_ms and isfinite(c) and c > 0:
            out[t] = c
    return [out[t] for t in sorted(out)]


def score(closes, lookbacks=(14, 28, 56), skip=1):
    """Среднее доходностей за lookbacks, конец окна сдвинут на skip дней назад. None, если истории мало."""
    need = max(lookbacks) + skip + 1
    if len(closes) < need:
        return None
    end = closes[-1 - skip]
    return sum(end / closes[-1 - skip - k] - 1 for k in lookbacks) / len(lookbacks)


def select(scores, n_long=5, n_short=5):
    ranked = sorted(scores.items(), key=lambda kv: (kv[1], kv[0]))
    if len(ranked) < n_long + n_short:
        return [], []
    return [s for s, _ in ranked[::-1][:n_long]], [s for s, _ in ranked[:n_short]]


def universe(tickers, size, min_qv):
    rows = sorted(((v['qv'], s) for s, v in tickers.items() if v['qv'] >= min_qv), reverse=True)
    return [s for _, s in rows[:size]]


def _unrealized(ml, tickers):
    total = 0.0
    for p in ml['positions']:
        last = (tickers.get(p['sym']) or {}).get('last', p['entry'])
        total += p['side'] * p['notional'] * (last / p['entry'] - 1)
    return total


def equity(ml, tickers):
    return ml['equity'] + _unrealized(ml, tickers)


def _accrue_funding(ml, funding, now_ms):
    dt = min(max(now_ms - ml.get('last_ms', now_ms), 0), DAY) / (8 * HOUR)
    for p in ml['positions']:
        r = (funding.get(p['sym']) or {}).get('pct8h')
        if r is None:
            continue
        cash = -p['side'] * p['notional'] * (r / 100) * dt       # long платит при положительном funding
        ml['equity'] += cash
        ml['funding_net'] = ml.get('funding_net', 0.0) + cash


def update(state, fetch, feed, now_ms, cfg, sleep=time.sleep):
    """Один вызов за запуск скана. Возвращает краткий статус (для diagnostics), состояние — в state['momentum_ls']."""
    if not cfg.get('enabled', True):
        return {'status': 'DISABLED'}
    tickers = feed.tickers()
    if not tickers:
        return {'status': 'TICKERS_UNAVAILABLE'}
    ml = state.setdefault('momentum_ls', {})
    if 'equity' not in ml:
        ml.update(equity=float(cfg.get('start_equity', 100.0)), positions=[], bucket=None, rebalances=0,
                  fees_paid=0.0, funding_net=0.0, curve={}, last_ms=now_ms, started_ms=now_ms)
    funding = feed.funding()
    _accrue_funding(ml, funding, now_ms)
    ml['last_ms'] = now_ms
    status = {'status': 'MARK_TO_MARKET'}
    days = max(int(cfg.get('rebalance_days', 5)), 1)
    bucket = (now_ms // DAY) // days
    if ml.get('bucket') != bucket and now_ms >= ml.get('retry_after_ms', 0):
        status = rebalance(ml, tickers, fetch, now_ms, cfg, sleep)
        if status['status'] == 'REBALANCED':
            ml['bucket'] = bucket
            ml.pop('retry_after_ms', None)
        elif status['status'] != 'REBALANCE_PARTIAL':
            ml['retry_after_ms'] = now_ms + HOUR
    eq = equity(ml, tickers)
    ml['curve'][time.strftime('%Y-%m-%d', time.gmtime(now_ms / 1000))] = round(eq, 4)
    for k in sorted(ml['curve'])[:-int(cfg.get('curve_keep_days', 120))]:
        del ml['curve'][k]
    ml['last_equity'] = round(eq, 4)
    status['equity'] = round(eq, 2)
    return status


def _score_one(s, fetch, today0, lbs, skip, limit, pace):
    time.sleep(pace)
    doc = fetch(KLINE_URL, {'symbol': s + '-USDT', 'interval': '1d', 'limit': limit})
    return score(parse_daily(doc, today0), lbs, skip)


def rebalance(ml, tickers, fetch, now_ms, cfg, sleep=time.sleep):
    """Широкая вселенная: все перпетуалы выше низкого порога 24h-объёма. Дневные свечи грузятся пулом потоков, прогресс
    кэшируется в ml['pending'] (публичные цены) — если не уложились в time_budget_s, следующий запуск продолжает с места остановки."""
    from concurrent.futures import ThreadPoolExecutor
    today0 = now_ms // DAY * DAY
    lbs = tuple(int(x) for x in cfg.get('lookbacks_days', (14, 28, 56)))
    skip = int(cfg.get('skip_days', 1))
    syms = universe(tickers, int(cfg.get('universe_size', 600)), float(cfg.get('min_quote_volume_usd', 1_000_000)))
    pend = ml.get('pending') or {}
    if pend.get('today0') != today0:
        pend = {'today0': today0, 'scores': {}, 'tried': []}
    scores, tried = dict(pend['scores']), set(pend['tried'])
    todo = [s for s in syms if s not in tried]
    limit = max(lbs) + skip + 8
    pace = float(cfg.get('pace_s', 0.1))
    t0, budget = time.time(), float(cfg.get('time_budget_s', 150))
    fails, cut = 0, False
    workers = max(int(cfg.get('workers', 4)), 1)
    for i in range(0, len(todo), workers * 4):
        if time.time() - t0 > budget:
            cut = True
            break
        chunk = todo[i:i + workers * 4]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [(s, ex.submit(_score_one, s, fetch, today0, lbs, skip, limit, pace)) for s in chunk]
            for s, f in futs:
                tried.add(s)
                try:
                    sc = f.result()
                except Exception:
                    fails += 1
                    continue
                if sc is not None:
                    scores[s] = sc
    ml['pending'] = {'today0': today0, 'scores': {k: round(v, 6) for k, v in scores.items()}, 'tried': sorted(tried)}
    if cut:
        return {'status': 'REBALANCE_PARTIAL', 'universe': len(syms), 'scored': len(scores), 'failed': fails}
    scores = {k: v for k, v in scores.items() if k in set(syms)}
    n_long, n_short = int(cfg.get('n_long', 5)), int(cfg.get('n_short', 5))
    longs, shorts = select(scores, n_long, n_short)
    if not longs or len(scores) < max(int(len(syms) * 0.5), n_long + n_short):
        ml.pop('pending', None)
        return {'status': 'REBALANCE_SKIPPED_DATA', 'universe': len(syms), 'scored': len(scores), 'failed': fails}
    fee = float(cfg.get('fee_pct', 0.05)) / 100
    # закрыть старые позиции: реализуем PnL и комиссию закрытия
    for p in ml['positions']:
        last = (tickers.get(p['sym']) or {}).get('last', p['entry'])
        ml['equity'] += p['side'] * p['notional'] * (last / p['entry'] - 1) - p['notional'] * fee
        ml['fees_paid'] += p['notional'] * fee
    n = len(longs) + len(shorts)
    notional = ml['equity'] / n
    ml['positions'] = [{'sym': s, 'side': side, 'entry': tickers[s]['last'], 'notional': notional}
                       for side, group in ((1, longs), (-1, shorts)) for s in group]
    open_fee = notional * n * fee
    ml['equity'] -= open_fee
    ml['fees_paid'] += open_fee
    ml['rebalances'] += 1
    ml['last_rebalance_ms'] = now_ms
    ml['universe_n'] = len(scores)
    ml.pop('pending', None)
    ml['longs'], ml['shorts'] = longs, shorts          # публичные тикеры из рыночного рейтинга (не позиции пользователя)
    return {'status': 'REBALANCED', 'universe': len(syms), 'scored': len(scores), 'failed': fails}


def summary(state, cfg=None):
    ml = state.get('momentum_ls')
    if not ml or 'equity' not in ml:
        return None
    start = float((cfg or {}).get('start_equity', 100.0))
    eq = ml.get('last_equity', ml['equity'])
    return {'equity': eq, 'return_pct': round((eq / start - 1) * 100, 2), 'rebalances': ml['rebalances'],
            'fees_paid': round(ml['fees_paid'], 3), 'funding_net': round(ml.get('funding_net', 0.0), 3),
            'longs': ml.get('longs', []), 'shorts': ml.get('shorts', []), 'universe': ml.get('universe_n'),
            'since': time.strftime('%Y-%m-%d', time.gmtime(ml.get('started_ms', 0) / 1000)),
            'last_rebalance': time.strftime('%Y-%m-%d', time.gmtime(ml.get('last_rebalance_ms', 0) / 1000))
            if ml.get('last_rebalance_ms') else None}


def summary_text(state, cfg=None):
    s = summary(state, cfg)
    if not s:
        return None
    return (f"📈 {NAME} (paper): капитал {s['equity']:.2f} ({s['return_pct']:+.2f}%) с {s['since']}, "
            f"ребалансов {s['rebalances']}, комиссии {s['fees_paid']:.2f}, funding {s['funding_net']:+.2f}. "
            f"Long: {', '.join(s['longs']) or '—'}; Short: {', '.join(s['shorts']) or '—'}.")
