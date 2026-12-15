"""MOMENTUM_LS_PORTFOLIO - 纸质 多单(LONG)/空单(SHORT)- 横截面动量投资组合（仅纸质，未发送至 Telegram，
老虎机/预算直播-信号 不使用）。

每天的每个 rebalance_days（在 00:00 UTC 边界，之后的第一个检查）都会获取广泛的宇宙（BingX 的所有 USDT 永续币）
24小时报价量不低于最低阈值min_quote_volume_usd，无“top-N”截止； TradFi/stables 除外），考虑的分数 = 平均回报
14/28/56 天（休息日 K线，最后一个skip_days被跳过），长top-5，短bottom-5，权重相等。
交易双方 0.05% 的佣金和资金（如果有公共资金）均被考虑在内。
state 仅存储市场数据（价格 入场、虚拟资本）；没有帐户详细信息。
白天负荷大 K线 — 仅在重新平衡当天，否则每次发布都会发出一个代码请求。"""
import time
from math import isfinite

DAY = 86_400_000
HOUR = 3_600_000
NAME = 'MOMENTUM_LS_PORTFOLIO'
KLINE_URL = 'https://open-api.bingx.com/openApi/swap/v3/quote/klines'


def parse_daily(doc, today0_ms):
    """白天休息 K线 （升序），没有当前未关闭的。"""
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
    """回溯的平均回报，窗口的末端在几天前被跳过了。如果没有足够的历史记录，则不会。"""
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
        cash = -p['side'] * p['notional'] * (r / 100) * dt       # 长期支付正资金
        ml['equity'] += cash
        ml['funding_net'] = ml.get('funding_net', 0.0) + cash


def update(state, fetch, feed, now_ms, cfg, sleep=time.sleep):
    """每次扫描启动一次调用。返回一个简短的状态（用于诊断），状态为state['momentum_ls']。"""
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
    """广阔的宇宙：所有永续合约均高于 24 小时成交量下限。白天 K线 线程池加载，进度
    缓存在 ml['pending'] （公开价格）中 - 如果未满足 time_budget_s，则下次启动将从停止的位置继续。"""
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
    # 平掉旧仓位：我们实施盈亏和平仓佣金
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
    ml['longs'], ml['shorts'] = longs, shorts          # 来自市场排名的公开股票代码（而非用户位置）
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
    return (f"📈 {NAME} （论文）：资本{s['equity']:.2f} ({s['return_pct']:+.2f}%) 与 {s['since']}, "
            f"重新平衡 {s['rebalances']}, 佣金 {s['fees_paid']:.2f}, funding {s['funding_net']:+.2f}. "
            f"Long: {', '.join(s['longs']) or '—'}; Short: {', '.join(s['shorts']) or '—'}.")
