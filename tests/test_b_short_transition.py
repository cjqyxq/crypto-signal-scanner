import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import public_signals as ps
from test_public_signals import S, NOW, row

SA = dict(S, only_a_signals=True)           # 战斗模式：只发送A，例外是B-空单(SHORT) 转型中


def grade(g, score=5.0):
    return {'grade': g, 'score': score, 'parts': {}}


class BShortTransitionTests(unittest.TestCase):
    def run_prepare(self, rows, g='B', regime='TRANSITION', settings=None, state=None):
        state = state if state is not None else {'notified': {}}
        with mock.patch.object(ps, 'btc_regime', return_value=regime), \
                mock.patch.object(ps, 'grade_signal', return_value=grade(g)):
            out = ps.prepare('/tmp', {'trades': rows}, {'trades': []}, state, {}, NOW, None, settings or SA)
        return out, state

    def test_defaults(self):
        c = ps.DEFAULTS['b_short_transition']
        self.assertEqual((c['enabled'], c['regimes'], c['risk_cap_pct'], c['max_leverage']), (True, ['TRANSITION'], 1.0, 5))

    def test_b_short_in_transition_is_sent_with_cap_and_label(self):
        (notes, rep), st = self.run_prepare([row(rid='b1')])
        self.assertEqual(len(notes), 1)
        text = notes[0][1]
        self.assertIn('[B · TRANSITION · 风险 1%]', text)
        self.assertIn('SHORT', text)
        self.assertIn('例外: B 级做空', text)
        sent = st['public_signals']['sent']['b1'] if 'public_signals' in st else None
        # 风险不高于1%（2%模型权重降低至1%）
        self.assertIn('含费风险 $0.80 (1.00%)', text)
        self.assertIn('保证金 5×', text)
        self.assertNotIn('10×', text)

    def test_counts_toward_daily_cap_and_book(self):
        s2 = dict(SA, max_signals_per_day=1)
        (notes, rep), st = self.run_prepare([row(rid='b1', symbol='DOGE'), row(rid='b2', symbol='ADA')], settings=s2)
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')], ['PUBLIC_SIGNAL:b1'])
        reasons = [x['reason'] for x in rep['skips_this_run']]
        self.assertIn('MAX_SIGNALS_PER_DAY_1', reasons)
        day = ps._utc_key(NOW)
        self.assertEqual(st['public_signals']['stats']['days'][day]['sent_b_transition'], 1)
        self.assertTrue(st['public_signals']['sent']['b1']['b_transition'])

    def test_not_for_other_regimes_or_long_or_other_grades(self):
        for regime in ('RANGE', 'DOWNTREND', 'UPTREND'):
            (notes, rep), st = self.run_prepare([row(rid='x' + regime)], regime=regime)
            self.assertEqual(len(notes), 0, regime)
            self.assertIn(f'GRADE_B_NOT_SENT_PAPER_TRACKED', [x['reason'] for x in rep['skips_this_run']])
        (notes, rep), st = self.run_prepare([row(rid='c1')], g='C')
        self.assertEqual(len(notes), 0)
        (notes, rep), st = self.run_prepare([row(rid='a1')], g='A')              # A照常发送，不带标记
        self.assertEqual(len(notes), 1)
        self.assertNotIn('异常', notes[0][1])
        self.assertIn('[A]', notes[0][1])

    def test_long_in_transition_stays_blocked(self):
        lm = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'
        r = row(strategy=lm, ref=100.0, stop=97.0, take=106.0, side='LONG', rid='L1')
        (notes, rep), st = self.run_prepare([r])
        self.assertEqual(len(notes), 0)
        self.assertEqual(rep['skips_this_run'][0]['reason'], 'BTC_4H_TRANSITION_LONG')

    def test_disabled_in_settings(self):
        s2 = dict(SA, b_short_transition=dict(ps.DEFAULTS['b_short_transition'], enabled=False))
        (notes, rep), st = self.run_prepare([row(rid='b1')], settings=s2)
        self.assertEqual(len(notes), 0)

    def test_cap_and_leverage_configurable_and_streak_boost_cannot_exceed_cap(self):
        s2 = dict(SA, b_short_transition=dict(ps.DEFAULTS['b_short_transition'], risk_cap_pct=0.5, max_leverage=3))
        (notes, rep), st = self.run_prepare([row(rid='b1')], settings=s2)
        text = notes[0][1]
        self.assertIn('[B · TRANSITION · 风险 0.5%]', text)
        self.assertIn('含费风险 $0.40 (0.50%)', text)
        self.assertNotIn('5×', text.split('杠杆')[1].split('\n')[0])

    def test_regimes_configurable(self):
        s2 = dict(SA, b_short_transition=dict(ps.DEFAULTS['b_short_transition'], regimes=['TRANSITION', 'RANGE']))
        (notes, rep), st = self.run_prepare([row(rid='b1')], regime='RANGE', settings=s2)
        self.assertEqual(len(notes), 1)
        self.assertIn('[B · RANGE · 风险 1%]', notes[0][1])

    def closed(self, n, r):
        ts = NOW - 3_600_000
        sent = {f'x{i}': {'ts': ts, 'strategy': 'OI_PRICE_EXPANSION_PROXY_SHORT_1H', 'symbol': f'X{i}', 'status': 'closed',
                          'r': r, 'closed_ms': ts, 'risk_pct': 2.0, 'exit_reason': 'stop'} for i in range(n)}
        return {'notified': {}, 'public_signals': {'sent': sent, 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}

    def test_daily_protection_applies_to_exception(self):
        # 每天−3%：止损级 风控保护 块和 B 异常
        (notes, rep), st = self.run_prepare([row(rid='b1', symbol='NEW')], state=self.closed(3, -0.5))
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')], [])
        self.assertEqual(rep['protection_tier'], 'STOP')
        # −2%：风险×0.5（2%→1%），不高于上限
        (notes, rep), st = self.run_prepare([row(rid='b1', symbol='NEW')], state=self.closed(1, -1.0))
        sig = [t for k, t in notes if k.startswith('PUBLIC_SIGNAL')]
        self.assertEqual(len(sig), 1)
        self.assertIn('[B · TRANSITION · 风险 1%]', sig[0])
        self.assertIn('风控保护: 风险 ×0.5', sig[0])


if __name__ == '__main__':
    unittest.main()
