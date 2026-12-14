import sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import vwap_range as vr
import paper_journal as pj

H1 = 3_600_000
T0 = 1_700_000_000_000 - (1_700_000_000_000 % H1)


def mk(closes, vol=100.0, hl=0.0):
    out = []
    for i, c in enumerate(closes):
        out.append({'t': T0 + i * H1, 'o': c, 'h': c + hl, 'l': c - hl, 'c': c, 'v': vol})
    return out


def flat_then_spike(n=90, spike=6.0):
    # чередование ±0.3 вокруг 100 (флэт), последний бар — резкий выброс вверх/вниз
    closes = [100 + (1.0 if i % 2 else -1.0) for i in range(n)]   # путь ~2 за бар => ER мал даже при выбросе
    closes[-1] = 100 + spike
    return mk(closes, hl=0.1)


class Calc(unittest.TestCase):
    def test_vwap_sigma_volume_weighted(self):
        bars = mk([100, 100, 110, 90] * 3, hl=0.0)
        vw, sd = vr.vwap_sigma(bars, 12)
        self.assertAlmostEqual(vw, 100.0)
        self.assertAlmostEqual(sd, (6 * 100) ** 0.5 / 12 ** 0.5, places=6)
        # разный объём: тяжёлый бар тянет VWAP к себе
        b2 = mk([100] * 11 + [110])
        b2[-1]['v'] = 1100.0
        vw2, _ = vr.vwap_sigma(b2, 12)
        self.assertGreater(vw2, 104)

    def test_efficiency_ratio(self):
        trend = mk([100 + i for i in range(80)])
        self.assertAlmostEqual(vr.efficiency_ratio(trend, 72), 1.0)
        flat = mk([100 + (1 if i % 2 else -1) for i in range(80)])
        self.assertLess(vr.efficiency_ratio(flat, 72), 0.10)
        self.assertIsNone(vr.efficiency_ratio(trend[:10], 72))


class Signals(unittest.TestCase):
    def test_short_on_upper_deviation(self):
        z, st = vr.candidate('AAA', flat_then_spike(spike=6.0))
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual(z['side'], 'SHORT')
        self.assertEqual(z['strategy'], vr.NAME)
        px, tp, stop = z['reference_close'], z['take'], z['stop']
        self.assertEqual(tp, z['vwap_entry'])
        self.assertLess(tp, px)
        self.assertAlmostEqual(px - tp, (stop - px) / 1.5, places=9)   # стоп = 1.5 расстояния до цели
        self.assertAlmostEqual(z['reward_r'], 0.6667, places=3)
        self.assertLess(z['er72'], 0.10)

    def test_long_on_lower_deviation(self):
        z, st = vr.candidate('AAA', flat_then_spike(spike=-6.0))
        self.assertEqual((st, z['side']), ('CANDIDATE', 'LONG'))
        px, tp, stop = z['reference_close'], z['take'], z['stop']
        self.assertGreater(tp, px)
        self.assertLess(stop, px)
        self.assertAlmostEqual(tp - px, (px - stop) / 1.5, places=9)

    def test_not_flat_no_signal(self):
        closes = [100 + 0.5 * i for i in range(90)]
        closes[-1] += 8
        z, st = vr.candidate('AAA', mk(closes, hl=0.1))
        self.assertIsNone(z)
        self.assertEqual(st, 'NOT_FLAT')

    def test_inside_bands(self):
        bars = mk([100 + (0.3 if i % 2 else -0.3) for i in range(90)], hl=0.1)
        z, st = vr.candidate('AAA', bars)
        self.assertIsNone(z)
        self.assertEqual(st, 'INSIDE_BANDS')

    def test_short_history(self):
        z, st = vr.candidate('AAA', flat_then_spike(n=40))
        self.assertEqual((z, st), (None, 'DATA_MISSING'))

    def test_no_min_stop_2pct_forced_but_annotated(self):
        closes = [100 + (0.2 if i % 2 else -0.2) for i in range(90)]
        closes[-1] = 100.5
        z, st = vr.candidate('AAA', mk(closes))
        self.assertEqual(st, 'CANDIDATE')
        self.assertIsNotNone(z)
        self.assertLess(z['stop_pct_actual'], 2.0)          # стоп не расширяется до 2%
        self.assertTrue(z['stop_below_live_min'])


class Journal(unittest.TestCase):
    def _cand(self, z, now_off=60_000):
        c = pj.with_full_stop_policy(dict(z))
        c['registered_at_ms'] = z['signal_open_ms'] + H1 + now_off
        return c

    def test_fixed_take_not_rewritten(self):
        z, _ = vr.candidate('AAA', flat_then_spike())
        c = pj.with_full_stop_policy(dict(z))
        self.assertEqual(c['take'], z['take'])
        j = {'trades': []}
        a = {}
        self.assertTrue(pj.register(j, self._cand(z), audit=a), a)
        self.assertEqual(j['trades'][0]['take'], z['take'])
        self.assertEqual(j['trades'][0]['stop'], z['stop'])
        self.assertTrue(j['trades'][0]['stop_below_live_min'] in (True, False))

    def test_one_open_per_symbol(self):
        z, _ = vr.candidate('AAA', flat_then_spike())
        j = {'trades': []}
        self.assertTrue(pj.register(j, self._cand(z)))
        z2 = dict(z, signal_open_ms=z['signal_open_ms'] + H1, side='LONG')
        z2['stop'], z2['take'] = z2['reference_close'] - 3, z2['reference_close'] + 2
        a = {}
        self.assertFalse(pj.register(j, self._cand(z2), audit=a))
        self.assertEqual(a['reason'], 'ACTIVE_SAME_MODEL_SYMBOL')

    def test_hold_48_bars(self):
        self.assertEqual(pj.HOLDS[vr.NAME], 48)
        import public_signals as ps
        self.assertEqual(ps.DEFAULTS['time_exit']['bars_by_model'][vr.NAME], 48)
        self.assertIn(vr.NAME, ps.DEFAULTS['active_models'])   # live с 14.12.2026 (ранее paper_only)
        self.assertNotIn(vr.NAME, ps.DEFAULTS['paper_only_models'])


class Tags(unittest.TestCase):
    def test_what_if_tags(self):
        import public_signals as ps
        s = ps.DEFAULTS
        t = {'side': 'SHORT', 'stop_below_live_min': True, 'er72': 0.05}
        out = ps.vwap_tags(t, 'UP', 'UP', s)
        self.assertTrue(out['stop_below_live_min'])
        self.assertIn('would_block_regime', out)
        self.assertTrue(out['would_block_shock'])
        out = ps.vwap_tags({'side': 'LONG'}, 'FLAT', 'UP', s)
        self.assertFalse(out['would_block_shock'])


    def test_would_block_regime_follows_new_short_rule(self):
        import public_signals as ps
        s = ps.DEFAULTS
        self.assertFalse(ps.vwap_tags({'side': 'SHORT'}, 'TRANSITION', 'NONE', s)['would_block_regime'])
        self.assertTrue(ps.vwap_tags({'side': 'SHORT'}, 'UNKNOWN', 'NONE', s)['would_block_regime'])
        self.assertTrue(ps.vwap_tags({'side': 'LONG'}, 'TRANSITION', 'NONE', s)['would_block_regime'])


if __name__ == '__main__':
    unittest.main()
