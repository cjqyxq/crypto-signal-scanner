"""Бэктест RS_LONG_VS_BTC_DOWN_1H на публичных 1h/4h свечах BingX USDT-перпов (только GET, ордеров нет).

Использует ту же функцию `rs_long_vs_btc.signal`, тот же бумажный журнал (paper_journal.register/advance: вход по открытию свечи
ПОСЛЕ наблюдения сигнала, комиссии+проскальзывание журнала, выход по времени 24 бара) и учёт «частичная фиксация 50% на +1R +
трейлинг остатка» (exit_sim.simulate_trail). Данные: `python3 rs_long_backtest.py fetch DIR` (кэш JSON), затем `... run DIR`.
Варианты заданы заранее (VARIANTS), не подбирались по результату."""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import exit_sim
import paper_journal as pj
import rs_long_vs_btc as rs
from market_regime_gate import _asof_4h

H1 = 3_600_000
DAY = 24 * H1
KL = rs.KLINE

VARIANTS = {
    'A_BASE': dict(ret_hours=12, min_outperf_pct=3.0, min_vol_ratio=1.0, ema_bars=20),
    'B_STRONG': dict(ret_hours=24, min_outperf_pct=5.0, min_vol_ratio=1.5, ema_bars=20),
    'C_STRUCT': dict(ret_hours=12, min_outperf_pct=3.0, min_vol_ratio=1.0, structure=True, break_bars=12),
    'D_BTC_FALLING': dict(ret_hours=12, min_outperf_pct=3.0, min_vol_ratio=1.0, ema_bars=20, btc_ret_max_pct=-0.5),
}


def _get(params, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(KL + '?' + urllib.parse.urlencode(params), headers={'User-Agent': 'rs-backtest'})
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r)
        except Exception:
            time.sleep(1 + i)
    return None


def _pages(sym, itv, pages, end):
    out = {}
    for _ in range(pages):
        rows = ((_get({'symbol': sym + '-USDT', 'interval': itv, 'limit': 1000, 'endTime': end}) or {}).get('data')) or []
        if not rows:
            break
        for r in rows:
            out[int(r['time'])] = [float(r['open']), float(r['high']), float(r['low']), float(r['close']), float(r['volume'])]
        end = min(out) - 1
    return out


def fetch(dirname, min_volume=0.0, workers=8):
    os.makedirs(dirname, exist_ok=True)
    now = int(time.time() * 1000)
    tk = json.load(urllib.request.urlopen(rs.TICKER, timeout=20))
    syms = [(float(r['quoteVolume']), r['symbol'][:-5]) for r in tk['data'] if r['symbol'].endswith('-USDT')]
    syms = [(v, s) for v, s in syms if s in set(rs.universe({'code': 0, 'data': tk['data']}, {'min_quote_volume_usd': min_volume})) | {'BTC'}]
    json.dump(sorted(syms, reverse=True), open(os.path.join(dirname, 'universe.json'), 'w'))
    with ThreadPoolExecutor(workers) as ex:
        for s, b in zip([s for _, s in syms], ex.map(lambda s: _pages(s, '1h', 2, now), [s for _, s in syms])):
            json.dump(b, open(os.path.join(dirname, f'{s}_1h.json'), 'w'))
    json.dump(_pages('BTC', '4h', 1, now), open(os.path.join(dirname, 'BTC_4h.json'), 'w'))


def load(dirname):
    def mk(d, step):
        return [{'t': int(t), 'o': v[0], 'h': v[1], 'l': v[2], 'c': v[3], 'v': v[4]} for t, v in sorted(d.items(), key=lambda x: int(x[0]))
                if int(t) + step <= NOW_MS]
    uni = json.load(open(os.path.join(dirname, 'universe.json')))
    data = {}
    for v, s in uni:
        try:
            data[s] = (v, mk(json.load(open(os.path.join(dirname, f'{s}_1h.json'))), H1))
        except Exception:
            pass
    btc4 = mk(json.load(open(os.path.join(dirname, 'BTC_4h.json'))), 4 * H1)
    return data, btc4


NOW_MS = int(time.time() * 1000)


def day(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%d')


def stats(rs_list):
    n = len(rs_list)
    if not n:
        return {'n': 0}
    w = sum(r for r in rs_list if r > 0)
    l = -sum(r for r in rs_list if r < 0)
    return {'n': n, 'wr': round(100 * sum(r > 0 for r in rs_list) / n, 1), 'total_r': round(sum(rs_list), 2),
            'avg_r': round(sum(rs_list) / n, 3), 'pf': round(w / l, 2) if l > 0 else None}


def run(dirname, days=60, min_volume=0.0, variants=None, trail=None, limits=None):
    """limits = {'top_k_per_hour': N, 'max_open': M, 'max_per_day': D} — те же ограничения, что у живого paper-скана
    (лучшие по обгону BTC; число открытых и новых за сутки). None — без ограничений."""
    limits = limits or {}
    data, btc4 = load(dirname)
    btc = data['BTC'][1]
    bidx = {b['t']: i for i, b in enumerate(btc)}
    t_end = btc[-1]['t']
    t_start = t_end - days * DAY
    regime = {}
    for b in btc:
        if b['t'] >= t_start:
            regime[b['t']] = _asof_4h({('BTC', '4h'): btc4}, 'BTC', b['t'] + H1).get('regime', 'UNKNOWN')
    btc_day = {}
    for b in btc:
        d = day(b['t'])
        btc_day.setdefault(d, [b['o'], b['c']])[1] = b['c']
    sharp = {d for d, (o, c) in btc_day.items() if c / o - 1 <= -0.03}
    syms = {s: (v, bars, {x['t']: i for i, x in enumerate(bars)}) for s, (v, bars) in data.items()
            if s != 'BTC' and v >= min_volume and len(bars) >= 80}
    out = {}
    for name, vcfg in (variants or VARIANTS).items():
        cfg = dict(rs.DEFAULT, **vcfg, _variant=name)
        trades, blocked, per_day = [], {}, {}
        t = t_start
        while t + 4 * H1 <= t_end:
            reg = regime.get(t)
            if reg in cfg['regimes'] and t in bidx:
                j = bidx[t]
                cands = []
                for sym, (vol, bars, ix) in syms.items():
                    i = ix.get(t)
                    if i is None or i < 60 or blocked.get(sym, 0) > t:
                        continue
                    z, st = rs.signal(sym, bars[max(0, i - 119):i + 1], btc[max(0, j - 119):j + 1], reg, cfg)
                    if z:
                        cands.append(z)
                cands.sort(key=lambda z: -z['rs_outperf_pct'])
                if limits.get('top_k_per_hour'):
                    cands = cands[:int(limits['top_k_per_hour'])]
                n_open = sum(1 for tr in trades if tr['exit_journal_ms'] > t + H1)
                for z in cands:
                    if limits.get('max_open') and n_open >= int(limits['max_open']):
                        break
                    if limits.get('max_per_day') and per_day.get(day(t), 0) >= int(limits['max_per_day']):
                        break
                    sym = z['symbol']
                    bars = syms[sym][1]
                    z = pj.with_full_stop_policy(dict(z, registered_at_ms=t + H1 + 15 * 60_000))
                    jr = {'trades': []}
                    pj.register(jr, z)
                    if not jr['trades']:
                        continue
                    pj.advance(jr, {(sym, '1h'): [x for x in bars if x['t'] > t]})
                    tj = jr['trades'][0]
                    if tj['status'] != 'closed':
                        if tj['status'] in ('pending', 'open'):
                            blocked[sym] = t_end + 1
                        continue
                    blocked[sym] = tj['exit_ms']
                    try:
                        rt = exit_sim.simulate_trail(tj, bars, None, trail)
                        rb = exit_sim.simulate(tj, bars, 'partial_be')
                    except Exception:
                        rt = rb = None
                    if rt is None:
                        continue
                    r_trail, done, exit_ms, ran = rt
                    per_day[day(t)] = per_day.get(day(t), 0) + 1
                    n_open += 1
                    trades.append({'sym': sym, 'entry_ms': tj['entry_ms'], 'exit_ms': int(exit_ms), 'exit_journal_ms': tj['exit_ms'],
                                   'r_plain': tj['net_r'], 'r_pbe': rb if rb is not None else tj['net_r'], 'r_trail': r_trail,
                                   'runner_open': not done, 'ran': ran, 'reason': tj['reason'], 'regime': reg,
                                   'sig_day': day(t), 'sharp': day(t) in sharp, 'outperf': z['rs_outperf_pct']})
            t += H1
        out[name] = trades
    return out, sharp


def summarize(trades, key='r_trail'):
    rs_ = [t[key] for t in trades]
    s = stats(rs_)
    if not rs_:
        return s
    days_ = {}
    for t in trades:
        days_[day(t['exit_ms'])] = days_.get(day(t['exit_ms']), 0.0) + t[key]
    best = max(days_, key=lambda d: days_[d])
    s['best_day'] = best
    s['best_day_r'] = round(days_[best], 2)
    s['total_wo_best_day'] = round(sum(rs_) - days_[best], 2)
    w = sum(r for r in rs_ if r > 0) - max(days_[best], 0)
    return s


if __name__ == '__main__':
    cmd, d = sys.argv[1], sys.argv[2]
    if cmd == 'fetch':
        fetch(d)
    else:
        res, sharp = run(d)
        for k, v in res.items():
            print(k, json.dumps(summarize(v)))
