"""VWAP_RANGE_REV_1H 已转移为 ROLLING_VWAP_REV_SHORT_15M（2026 年 12 月 14 日）：风险 0.5%， 杠杆 ≤ 5×, 极限 入场,
普通的 过滤 live (评级、每日限额、BTC模式、 止损 ≥ 2%, 风控保护 仅由 信号）。针对她的“晋升候选人”警报
不再起作用了。纸质日记没有被触及。"""
import unittest
from unittest import mock

import promotion_alert as pa
import public_signals as ps
from test_bingx_account import acct, NOW
from test_risk_stages import S, prep, grade

VR = 'VWAP_RANGE_REV_1H'


def vrow(side='SHORT', symbol='XYZ', rid=None, stop_pct=3.0):
    sig = (NOW - 2 * 3_600_000) // 3_600_000 * 3_600_000
    if side == 'SHORT':
        stop, take = 100.0 * (1 + stop_pct / 100), 100.0 - 0.667 * stop_pct
    else:
        stop, take = 100.0 * (1 - stop_pct / 100), 100.0 + 0.667 * stop_pct
    return {'id': rid or f'{symbol}:1h:{VR}:{sig}', 'symbol': symbol, 'frame': '1h', 'strategy': VR, 'side': side,
            'signal_open_ms': sig, 'reference_close': 100.0, 'stop': stop, 'take': take, 'fixed_take': True, 'status': 'pending',
            'earliest_entry_ms': NOW + 3_600_000, 'registered_at_ms': NOW - 60_000}


def sigs(notes):
    return [n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]


class ListsTests(unittest.TestCase):
    def test_lists(self):
        s = ps.load_settings()
        self.assertIn(VR, s['active_models'])
        self.assertNotIn(VR, s['paper_only_models'])
        self.assertEqual(s['low_priority_models'][VR], 0.5)
        self.assertEqual(s['low_priority_models']['ROLLING_VWAP_REV_SHORT_15M'], 0.5)
        self.assertEqual(s['low_priority_models']['PUMP_FADE_SHORT_15M_1H'], 1.0)
        self.assertEqual(s['low_priority_max_leverage'], 5)
        self.assertIn(VR, s['risk_ramp']['exempt_low_priority_models'])
        self.assertIn('RS_LONG_VS_BTC_DOWN_1H', s['paper_only_models'])
        self.assertNotIn('VWAP_RANGE_MR_SENS_1H_PAPER', s['active_models'])       # 新的纸质模型无法翻译
        self.assertEqual(s['min_stop_pct'], 2.0)                                     # 过滤 没有被削弱
        self.assertTrue(ps.DEFAULTS['only_a_signals'])
        self.assertTrue(s['limit_entry']['enabled'])


class RiskLeverageTests(unittest.TestCase):
    def _check(self, notes, st):
        sg = sigs(notes)
        self.assertEqual(len(sg), 1)
        t = sg[0][1]
        self.assertIn('权重 0.5% 风险', t)
        self.assertIn('杠杆 5×', t)
        self.assertNotIn('杠杆 10×', t)
        self.assertIn('上限', t.lower())
        r = [v['risk_pct'] for v in st['public_signals']['sent'].values() if v['strategy'] == VR]
        self.assertEqual(len(r), 1)
        self.assertLessEqual(r[0], 0.5 + 1e-3)

    def test_stage1_short_and_long(self):
        for side, regime in (('SHORT', 'DOWNTREND'), ('LONG', 'UPTREND')):
            with grade('A'):
                (notes, rep), st, _ = prep([vrow(side)], acct(equity=100.0, closed_trades=3, peak_equity=100.0), regime=regime)
            self._check(notes, st)

    def test_stage2_still_half_percent(self):
        with grade('A'):
            (notes, rep), st, _ = prep([vrow()], acct(equity=100.0, closed_trades=12, peak_equity=100.0, net_pnl_since=5.0))
        self._check(notes, st)

    def test_streak_bonus_does_not_raise(self):
        s = dict(S, streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=True))
        with grade('A'), mock.patch.object(ps, 'streak_info', return_value={'active': True, 'n': 3}):
            (notes, rep), st, _ = prep([vrow()], acct(equity=100.0, closed_trades=12, peak_equity=100.0, net_pnl_since=5.0), settings=s)
        self._check(notes, st)

    def test_b_transition_short_exception_capped_at_half(self):
        with grade('B'):
            (notes, rep), st, _ = prep([vrow('SHORT')], acct(equity=100.0, closed_trades=3, peak_equity=100.0),
                                       settings=dict(S, only_a_signals=True), regime='TRANSITION')
        self._check(notes, st)


class LiveFiltersTests(unittest.TestCase):
    def test_grade_b_not_sent(self):
        with grade('B'):
            (notes, rep), st, _ = prep([vrow()], acct(equity=100.0, closed_trades=3), settings=dict(S, only_a_signals=True))
        self.assertEqual(sigs(notes), [])

    def test_stop_below_2pct_skipped(self):
        with grade('A'):
            (notes, rep), st, _ = prep([vrow(stop_pct=1.0)], acct(equity=100.0, closed_trades=3))
        self.assertEqual(sigs(notes), [])
        self.assertTrue(any('BELOW_2PCT' in x['reason'] for x in rep.get('skips_this_run', [])))

    def test_btc_regime_short_unknown_blocked(self):
        with grade('A'):
            (notes, rep), st, _ = prep([vrow('SHORT')], acct(equity=100.0, closed_trades=3), regime='UNKNOWN')
        self.assertEqual(sigs(notes), [])

    def test_btc_downtrend_blocks_long(self):
        with grade('A'):
            (notes, rep), st, _ = prep([vrow('LONG')], acct(equity=100.0, closed_trades=3), regime='DOWNTREND')
        self.assertEqual(sigs(notes), [])

    def test_low_priority_daily_slot_limit(self):
        rows = [vrow(symbol=s, rid=f'r{i}') for i, s in enumerate(('AAA', 'BBB', 'CCC'))]
        with grade('A'):
            (notes, rep), st, _ = prep(rows, acct(equity=100.0, closed_trades=3))
        self.assertEqual(len(sigs(notes)), 2)                                      # low_priority_max_per_day = 2


class PromotionAlertTests(unittest.TestCase):
    def test_alert_does_not_fire_for_promoted_model(self):
        paper = {str(i): {'strategy': VR, 'status': 'closed', 'r': 1.5 if i % 2 else -0.8, 'closed_ms': NOW - i * 86_400_000}
                 for i in range(60)}
        book = {'paper': paper, 'promotion_alerted': {VR: {'active': False, 'alerts': 1}}}
        notes = pa.evaluate(book, dict(ps.DEFAULTS), NOW)
        self.assertEqual([n for n in notes if VR in n[0]], [])
        st = pa.model_stats(book, set(ps.DEFAULTS['paper_only_models']), ps.DEFAULTS['active_models'])
        self.assertNotIn(VR, st)


if __name__ == '__main__':
    unittest.main()
