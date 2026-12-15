"""Real trade flow over the last 30-60 minutes for short-term CVD tagging (annotation only, never blocks).

Sources in order: Binance USDT-M futures aggTrades (fapi.binance.com) -> Binance spot mirror (data-api.binance.vision, working
from the USA) -> BingX public trades (/quote/trades, latest ~1000). isBuyerMaker=true 表示侵略者-卖方（出售）。
fapi/api from IP runners of GitHub (USA) often respond with HTTP 451 - then the mirror or BingX will work;数据来源是什么，
写在摘要中（只有来源名称，没有任何帐户数据）。
主路 - 1m-K线 with taker-buy volume (ONE request covers all 60 minutes even for BTC; aggTrades for BTC for 6 requests
仅约 1 分钟）。 aggTrades - 回退（如果未返回 K 线），则 BingX 进行交易。
Binance pagination goes backwards by aggregate-id (fromId), with a limit of pages per coin and requests per launch: for the most resourceful
coins, the window is not completely covered - then the actually covered part (cov_min) is used, and not made up."""
import json
import time
import urllib.parse
import urllib.request

SOURCES = (('binance_futures', 'https://fapi.binance.com/fapi/v1/aggTrades'),
           ('binance_spot_mirror', 'https://data-api.binance.vision/api/v3/aggTrades'))
KLINE_SOURCES = (('binance_futures', 'https://fapi.binance.com/fapi/v1/klines'),
                 ('binance_spot_mirror', 'https://data-api.binance.vision/api/v3/klines'))
BINGX_TRADES = 'https://open-api.bingx.com/openApi/swap/v2/quote/trades'


def http_json(url, params, timeout=8):
    req = urllib.request.Request(url + '?' + urllib.parse.urlencode(params),
                                 headers={'User-Agent': 'WealthScanner/0.1 public-market-data'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _sum(rows):
    buy = sell = 0.0
    for q, is_sell in rows:
        if is_sell:
            sell += q
        else:
            buy += q
    return buy, sell


def kline_window(fetch, url, symbol, now_ms, minutes, budget):
    """1m-K线 Binance (taker-buy base volume = aggressive purchases) for `minutes` min: one request."""
    if budget[0] <= 0:
        raise RuntimeError('budget')
    budget[0] -= 1
    rows = fetch(url, {'symbol': symbol + 'USDT', 'interval': '1m', 'limit': int(minutes) + 2})
    if not isinstance(rows, list):
        return None
    start = now_ms - minutes * 60_000
    seg = [r for r in rows if int(r[0]) >= start and int(r[6]) < now_ms + 60_000]
    if len(seg) < 3:
        return None
    vol = sum(float(r[5]) for r in seg)
    buy = sum(float(r[9]) for r in seg)
    if vol <= 0:
        return None
    return {'buy': buy, 'sell': max(vol - buy, 0.0), 'cov_min': float(min(len(seg), minutes)), 'requests': 1}


def binance_window(fetch, url, symbol, now_ms, minutes, max_pages, budget):
    """-> {'buy','sell','cov_min','requests'} 或无。预算 — 列表计数器 [剩余请求]。"""
    def get(params):
        if budget[0] <= 0:
            raise RuntimeError('budget')
        budget[0] -= 1
        return fetch(url, dict(params, symbol=symbol + 'USDT'))
    last = get({'limit': 1})
    if not last:
        return None
    end_id, end_t = int(last[-1]['a']), int(last[-1]['T'])
    start_t = end_t - minutes * 60_000
    rows, first_t, reqs, cur = [], end_t, 1, end_id
    while reqs <= max_pages:
        frm = max(cur - 999, 0)
        page = get({'fromId': frm, 'limit': 1000})
        reqs += 1
        if not page:
            break
        for x in page:
            t = int(x['T'])
            if start_t <= t <= end_t and int(x['a']) <= end_id:
                rows.append((float(x['q']), bool(x['m'])))
        first_t = min(first_t, int(page[0]['T']))
        if int(page[0]['T']) <= start_t or frm <= 1:
            break
        cur = frm - 1
    if not rows:
        return None
    buy, sell = _sum(rows)
    cov = min((end_t - max(first_t, start_t)) / 60_000, minutes)
    return {'buy': buy, 'sell': sell, 'cov_min': round(cov, 1), 'requests': reqs}


def bingx_window(fetch, symbol, now_ms, minutes, budget):
    if budget[0] <= 0:
        raise RuntimeError('budget')
    budget[0] -= 1
    doc = fetch(BINGX_TRADES, {'symbol': symbol + '-USDT', 'limit': 1000})
    data = doc.get('data') if isinstance(doc, dict) else None
    if not data:
        return None
    ts = [int(x['time']) for x in data]
    end_t, start_t = max(ts), max(ts) - minutes * 60_000
    rows = [(float(x['qty']), bool(x['isBuyerMaker'])) for x in data if int(x['time']) >= start_t]
    if not rows:
        return None
    buy, sell = _sum(rows)
    return {'buy': buy, 'sell': sell, 'cov_min': round((end_t - min(ts)) / 60_000, 1) if min(ts) > start_t else float(minutes),
            'requests': 1}


class FlowFeed:
    """每次启动的缓存和限制； errors by source are accumulated into errors (codes without sensitive data)."""

    def __init__(self, cfg, fetch=None):
        self.cfg = cfg or {}
        self.fetch = fetch or http_json
        self.budget = [int(self.cfg.get('agg_max_requests', 24))]
        self.cache, self.errors, self.source, self.ok, self.fail = {}, [], None, 0, 0
        self.t0 = None                          # time budget counting - from the first request, and not from the creation of the provider
        self.dead = set()

    def window(self, symbol, now_ms, minutes=None):
        minutes = int(minutes or self.cfg.get('short_minutes', 60))
        key = (symbol, minutes)
        if key in self.cache:
            return self.cache[key]
        res = None
        if self.t0 is None:
            self.t0 = time.time()
        if time.time() - self.t0 <= float(self.cfg.get('agg_time_budget_s', 40)):
            attempts = ([(n + '_klines1m', n, lambda u=u: kline_window(self.fetch, u, symbol, now_ms, minutes, self.budget))
                         for n, u in KLINE_SOURCES] +
                        [(n + '_aggtrades', n, lambda u=u: binance_window(self.fetch, u, symbol, now_ms, minutes,
                                                                        int(self.cfg.get('agg_max_pages', 6)), self.budget))
                         for n, u in SOURCES])
            for name, host, call in attempts:
                if host in self.dead:
                    continue
                try:
                    res = call()
                except Exception as e:
                    code = getattr(e, 'code', None) or type(e).__name__
                    if len(self.errors) < 8:
                        self.errors.append(f'{name}:{code}')
                    if code in (451, 403, 418, 429) or (isinstance(e, OSError) and not hasattr(e, 'code')):
                        self.dead.add(host)             # the host is closed for IP - we won’t hit it again in this launch
                    res = None
                if res:
                    res['src'] = name
                    break
            if not res:
                try:
                    res = bingx_window(self.fetch, symbol, now_ms, minutes, self.budget)
                    if res:
                        res['src'] = 'bingx_trades'
                except Exception as e:
                    if len(self.errors) < 8:
                        self.errors.append(f'bingx_trades:{getattr(e, "code", None) or type(e).__name__}')
                    res = None
        if res:
            self.ok += 1
            self.source = self.source or res['src']
        else:
            self.fail += 1
        self.cache[key] = res
        return res

    def summary(self):
        return {'agg_source': self.source, 'ok': self.ok, 'fail': self.fail, 'requests_left': self.budget[0],
                'errors': self.errors}


def flag(res, min_ratio=0.03, min_cov=3.0):
    """'UP' / 'DOWN' / 'FLAT' by delta share in turnover;无——数据不足。"""
    if not res or res['cov_min'] < min_cov:
        return None
    vol = res['buy'] + res['sell']
    if vol <= 0:
        return None
    ratio = (res['buy'] - res['sell']) / vol
    return 'UP' if ratio >= min_ratio else ('DOWN' if ratio <= -min_ratio else 'FLAT')
