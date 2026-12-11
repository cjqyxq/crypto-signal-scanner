"""RS_LONG_VS_BTC_DOWN_1H: сигнал (условия по отдельности), скан с лимитами/дедупом, paper-only, журнал, аннотации, бэктест-сводка."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import paper_journal as pj
import public_signals as ps
import promotion_alert as pa
import rs_long_backtest as bt
import rs_long_vs_btc as rs

H = 3_600_000
H4 = 4 * H
NOW = 1_800_000_000_000 // H4 * H4 + 5 * H4 + 20 * 60_000          # 20 минут после закрытия часового (и 4h) бара
SIG_T = NOW // H * H - H                                            # открытие последнего закрытого 1h-бара
N = 120


def mk(closes, vols=None, last_t=SIG_T):
    out = []
    for i, c in enumerate(closes):
        t = last_t - (len(closes) - 1 - i) * H
        o = closes[i - 1] if i else c
        out.append({'t': t, 'o': o, 'h': max(o, c) * 1.001, 'l': min(o, c) * 0.999, 'c': c, 'v': (vols[i] if vols else 100.0)})
    return out


def btc_falling(drop=2.0):
    closes = [100.0] * (N - 12) + [100.0 * (1 - drop / 100 * (k + 1) / 12) for k in range(12)]
    return mk(closes)


def strong_coin(gain=5.0, vol_last=300.0, ema_ok=True):
    base = 100.0 if ema_ok else 100.0
    closes = [base] * (N - 12) + [base * (1 + gain / 100 * (k + 1) / 12) for k in range(12)]
    vols = [100.0] * (N - 1) + [vol_last]
    return mk(closes, vols)


class SignalTests(unittest.TestCase):
    def test_all_conditions_pass(self):
        z, st = rs.signal('AAA', strong_coin(), btc_falling(), 'DOWNTREND')
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual((z['side'], z['frame'], z['strategy']), ('LONG', '1h', 'RS_LONG_VS_BTC_DOWN_1H'))
        self.assertGreater(z['rs_outperf_pct'], 6.5)
        self.assertGreaterEqual(z['stop_pct_actual'], 2.0)
        self.assertLess(z['stop'], z['reference_close'])
        self.assertGreater(z['take'], z['reference_close'])

    def test_each_gate_blocks(self):
        for regime in ('UPTREND', 'RANGE', 'UNKNOWN'):
            self.assertEqual(rs.signal('A', strong_coin(), btc_falling(), regime)[1], 'BTC_REGIME')
        self.assertEqual(rs.signal('A', strong_coin(), btc_falling(), 'TRANSITION')[1], 'CANDIDATE')
        self.assertEqual(rs.signal('A', strong_coin(gain=0.5), btc_falling(0.5), 'DOWNTREND')[1], 'NOT_STRONGER')
        self.assertEqual(rs.signal('A', strong_coin(), btc_falling(0.2), 'DOWNTREND')[1], 'BTC_NOT_FALLING')     # BTC ≤ −0.5% обязателен
        self.assertEqual(rs.signal('A', strong_coin(vol_last=50.0), btc_falling(), 'DOWNTREND')[1], 'LOW_VOLUME')
        self.assertEqual(rs.signal('A', strong_coin()[:-1], btc_falling(), 'DOWNTREND')[1], 'TIME_MISMATCH')
        self.assertEqual(rs.signal('A', strong_coin()[-10:], btc_falling(), 'DOWNTREND')[1], 'DATA_MISSING')

    def test_variants_a_without_btc_falling_and_ema_gate(self):
        cfg = {'btc_ret_max_pct': None}
        self.assertEqual(rs.signal('A', strong_coin(), btc_falling(0.2), 'DOWNTREND', cfg)[1], 'CANDIDATE')
        falling = mk([100.0] * (N - 12) + [100.0 * (1 - 0.1 * (k + 1) / 12) for k in range(12)])
        closes = [120.0] * (N - 13) + [100.0] * 13               # цена ниже EMA20 после обвала, затем рост 5% → ниже EMA
        c = mk(closes[:-12] + [closes[-12] * (1 + 0.05 * (k + 1) / 12) for k in range(12)], [100.0] * (N - 1) + [300.0])
        self.assertEqual(rs.signal('A', c, falling, 'DOWNTREND', cfg)[1], 'BELOW_EMA')

    def test_structure_variant(self):
        cfg = {'structure': True, 'btc_ret_max_pct': None}
        z, st = rs.signal('A', strong_coin(), btc_falling(), 'DOWNTREND', cfg)
        self.assertEqual(st, 'CANDIDATE')                           # растущая серия: пробой максимума и higher-low
        flat = mk([100.0] * (N - 1) + [100.0 * 1.06])
        self.assertIn(rs.signal('A', flat, btc_falling(), 'DOWNTREND', cfg)[1], ('NO_HIGHER_LOW', 'NO_BREAKOUT', 'CANDIDATE'))

    def test_stop_is_at_least_2pct_and_atr_wide_skips(self):
        z, _ = rs.signal('A', strong_coin(), btc_falling(), 'DOWNTREND')
        self.assertAlmostEqual(z['stop'], z['reference_close'] * (1 - z['stop_pct_actual'] / 100))
        self.assertGreaterEqual(z['stop_pct_actual'], 2.0)
        self.assertEqual(rs.signal('A', strong_coin(), btc_falling(), 'DOWNTREND', {'max_stop_pct': 1.0})[1], 'STOP_TOO_WIDE')


def doc(bars):
    return {'code': 0, 'data': [{'open': str(b['o']), 'high': str(b['h']), 'low': str(b['l']), 'close': str(b['c']),
                                 'volume': str(b['v']), 'time': b['t']} for b in reversed(bars)]}


def make_fetch(coins, btc_regime_down=True, calls=None):
    btc1 = btc_falling()
    btc4 = []
    price = 200.0
    for i in range(100):
        price *= 0.99 if btc_regime_down else 1.01
        btc4.append({'t': (SIG_T // H4 - 99 + i) * H4, 'o': price, 'h': price, 'l': price, 'c': price, 'v': 1.0})
    btc4 = [b for b in btc4 if b['t'] + H4 <= NOW]

    def fetch(url, params=None):
        if calls is not None:
            calls.append((url, dict(params or {})))
        if url == rs.TICKER:
            return {'code': 0, 'data': [{'symbol': s + '-USDT', 'quoteVolume': '900000'} for s in list(coins) + ['BTC']]}
        sym, itv = params['symbol'][:-5], params['interval']
        if sym == 'BTC':
            return doc(btc1 if itv == '1h' else btc4)
        return doc(coins[sym])
    return fetch


class ScanTests(unittest.TestCase):
    def coins(self, n=6):
        return {f'C{i}': strong_coin(gain=4.0 + i) for i in range(n)}

    def test_scan_sorts_by_outperformance_and_limits_per_run(self):
        st = {}
        out, info = rs.scan(st, NOW, dict(rs.DEFAULT, pace_s=0), make_fetch(self.coins()), sleep=lambda s: None)
        self.assertEqual(info['eligible'], 6)
        self.assertEqual([z['symbol'] for z in out], ['C5', 'C4', 'C3'])        # лучшие 3 (max_new_per_run)
        self.assertEqual(st['rs_long']['n'], 3)
        # тот же бар повторно (следующий запуск cron) — не дублируем
        out2, info2 = rs.scan(st, NOW + 15 * 60_000, dict(rs.DEFAULT, pace_s=0), make_fetch(self.coins()), sleep=lambda s: None)
        self.assertEqual((out2, info2['status']), ([], 'ALREADY_SCANNED_THIS_BAR'))

    def test_scan_respects_open_and_daily_caps(self):
        cfg = dict(rs.DEFAULT, pace_s=0, open_now=24)
        out, _ = rs.scan({}, NOW, cfg, make_fetch(self.coins()), sleep=lambda s: None)
        self.assertEqual(len(out), 1)                                          # max_open 25 − 24 открытых
        out, _ = rs.scan({}, NOW, dict(cfg, open_now=25), make_fetch(self.coins()), sleep=lambda s: None)
        self.assertEqual(out, [])
        st = {'rs_long': {'day': '2027-01-15', 'n': 24}}
        st['rs_long']['day'] = rs.time.strftime('%Y-%m-%d', rs.time.gmtime(SIG_T / 1000))
        out, _ = rs.scan(st, NOW, dict(rs.DEFAULT, pace_s=0), make_fetch(self.coins()), sleep=lambda s: None)
        self.assertEqual(out, [])                                              # max_per_day 24

    def test_scan_skips_coin_requests_when_btc_regime_wrong(self):
        calls = []
        out, info = rs.scan({}, NOW, dict(rs.DEFAULT, pace_s=0), make_fetch(self.coins(), btc_regime_down=False, calls=calls),
                            sleep=lambda s: None)
        self.assertEqual(out, [])
        self.assertTrue(info['status'].startswith('BTC_REGIME_'))
        self.assertTrue(all(c['symbol'].startswith('BTC') for u, c in calls if 'klines' in u))
        self.assertEqual(rs.scan({}, NOW, dict(rs.DEFAULT, enabled=False), make_fetch({}), sleep=lambda s: None)[1]['status'], 'DISABLED')

    def test_scan_never_raises_and_is_get_only(self):
        def boom(url, params=None):
            raise RuntimeError('x')
        self.assertTrue(rs.scan({}, NOW, dict(rs.DEFAULT), boom)[1]['status'].startswith('DATA_ERROR'))
        with open(rs.__file__, encoding='utf-8') as f:
            src = f.read()
        for bad in ('POST', 'order/place', 'trade/order', 'urlopen'):
            self.assertNotIn(bad, src)

    def test_universe_is_broad_and_excludes_btc_stables_noncrypto(self):
        raw = {'code': 0, 'data': [{'symbol': 'AAA-USDT', 'quoteVolume': '60000'}, {'symbol': 'BTC-USDT', 'quoteVolume': '9e9'},
                                   {'symbol': 'USDC-USDT', 'quoteVolume': '9e9'}, {'symbol': 'LOW-USDT', 'quoteVolume': '100'}]}
        self.assertEqual(rs.universe(raw, rs.DEFAULT), ['AAA'])
        self.assertEqual(len(rs.universe(raw, {'min_quote_volume_usd': 0})), 2)


class PaperOnlyTests(unittest.TestCase):
    def test_settings(self):
        s = ps.load_settings()
        self.assertIn('RS_LONG_VS_BTC_DOWN_1H', s['paper_only_models'])
        self.assertNotIn('RS_LONG_VS_BTC_DOWN_1H', s['active_models'])
        self.assertEqual(s['block_btc_4h_regimes_long'], ['TRANSITION', 'UNKNOWN', 'DOWNTREND'])   # живой блок лонгов не тронут
        self.assertTrue(s['rs_long']['enabled'])
        self.assertEqual((s['rs_long']['max_new_per_run'], s['rs_long']['max_open'], s['rs_long']['max_per_day']), (3, 25, 24))
        self.assertEqual(s['rs_long']['btc_ret_max_pct'], -0.5)
        self.assertEqual(s['rs_long'], {k: v for k, v in s['rs_long'].items()})
        for k, v in s['rs_long'].items():
            self.assertEqual(rs.DEFAULT.get(k, v), v, k)                       # настройки и модуль согласованы

    def test_journal_registers_and_holds(self):
        self.assertEqual(pj.HOLDS['RS_LONG_VS_BTC_DOWN_1H'], 24)
        z, _ = rs.signal('AAA', strong_coin(), btc_falling(), 'DOWNTREND')
        z = pj.with_full_stop_policy(dict(z, registered_at_ms=z['signal_open_ms'] + H + 15 * 60_000))
        jr = {'trades': []}
        pj.register(jr, z)
        self.assertEqual(len(jr['trades']), 1)
        self.assertEqual(jr['trades'][0]['rs_btc_regime'], 'DOWNTREND')
        pj.register(jr, dict(z, signal_open_ms=z['signal_open_ms'] + H, registered_at_ms=z['signal_open_ms'] + 2 * H + 60_000))
        self.assertEqual(len(jr['trades']), 1)                                 # одна активная позиция на символ и модель

    def test_prepare_never_sends_live_and_tags_paper(self):
        z, _ = rs.signal('AAA', strong_coin(), btc_falling(), 'DOWNTREND')
        sig = z['signal_open_ms']
        row = dict(z, id=f"AAA:1h:RS_LONG_VS_BTC_DOWN_1H:{sig}", status='pending', registered_at_ms=sig + H + 60_000,
                   earliest_entry_ms=sig + 2 * H)
        now = sig + H + 120_000
        st = {'notified': {}}
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'), redirect_stdout(io.StringIO()):
            notes, rep = ps.prepare(tempfile.mkdtemp(), {'trades': [row]}, {'trades': []}, st, {}, now, None,
                                    dict(ps.DEFAULTS, daily_report_telegram=False))
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')], [])
        rec = st['public_signals']['paper'][row['id']]
        self.assertTrue(rec['paper_only'])
        self.assertEqual(rec['regime'], 'DOWNTREND')
        self.assertTrue(rec['would_block_regime'])                              # живой фильтр заблокировал бы — аннотация
        self.assertEqual(rec['rs_btc_regime'], 'DOWNTREND')
        self.assertIn('RS_LONG_VS_BTC_DOWN_1H', rep['paper_only_models'])

    def test_promotion_alert_covers_model(self):
        books = {'paper': {str(i): {'strategy': 'RS_LONG_VS_BTC_DOWN_1H', 'status': 'closed', 'r': 1.5 if i % 2 else -1.0,
                                    'closed_ms': 1_800_000_000_000 + i * 86_400_000} for i in range(30)}}
        stt = pa.model_stats(books, set(ps.DEFAULTS['paper_only_models']), ps.DEFAULTS['active_models'])
        self.assertIn('RS_LONG_VS_BTC_DOWN_1H', stt)
        self.assertTrue(pa.qualifies(stt['RS_LONG_VS_BTC_DOWN_1H'], pa.DEFAULT))


class BacktestToolTests(unittest.TestCase):
    def test_stats_and_best_day(self):
        trades = [{'r_trail': 2.0, 'exit_ms': 1_800_000_000_000}, {'r_trail': -1.0, 'exit_ms': 1_800_000_000_000 + 86_400_000},
                  {'r_trail': -1.0, 'exit_ms': 1_800_000_000_000 + 2 * 86_400_000}]
        s = bt.summarize(trades)
        self.assertEqual((s['n'], s['total_r'], s['pf']), (3, 0.0, 1.0))
        self.assertEqual(s['total_wo_best_day'], -2.0)
        self.assertEqual(bt.stats([])['n'], 0)

    def test_variants_declared_in_advance(self):
        self.assertEqual(list(bt.VARIANTS), ['A_BASE', 'B_STRONG', 'C_STRUCT', 'D_BTC_FALLING'])
        d = ps.DEFAULTS['rs_long']
        for k, v in bt.VARIANTS['D_BTC_FALLING'].items():
            self.assertEqual(d[k], v)                                            # в paper ушёл именно вариант D


if __name__ == '__main__':
    unittest.main()
