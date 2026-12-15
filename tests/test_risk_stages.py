"""新的风险计划已上线-信号：第 1 阶段（2% / A 3%），第 2 阶段（10 次交易后净值为 4% / A 5%），
回撤 从高峰、天花板、低处 优先 和 B-TRANSITION ≤1%，每日缩放风控保护."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import public_signals as ps
from test_bingx_account import acct, row, NOW

RS = ps.DEFAULTS['risk_stages']
S = dict(ps.DEFAULTS, daily_report_telegram=False, only_a_signals=False,
         majors_only=dict(ps.DEFAULTS['majors_only'], auto=False), streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False),
         protection=dict(ps.DEFAULTS['protection'], disabled_until=None))          # 风控保护启用（在生产中暂时禁用，直到 12.12）
VWAP_LP = 'ROLLING_VWAP_REV_SHORT_15M'


def prep(rows, account, settings=None, state=None, regime='DOWNTREND'):
    state = state if state is not None else {'notified': {}}
    root = tempfile.mkdtemp()
    with mock.patch.object(ps, 'btc_regime', return_value=regime), mock.patch.object(ps, 'ACCOUNT', account), \
            redirect_stdout(io.StringIO()):
        out = ps.prepare(root, {'trades': rows}, {'trades': []}, state, {}, NOW, None, settings or S)
    return out, state, root


def grade(g):
    return mock.patch.object(ps, 'grade_signal', return_value={'grade': g, 'score': 8 if g == 'A' else 6, 'parts': {}})


def text(notes):
    return notes[0][1]


class ChoiceTests(unittest.TestCase):
    def c(self, count, pnl, eq=100.0, peak=100.0, cfg=RS):
        return ps.risk_stage_choice(cfg, count, pnl, eq, peak)

    def test_stage1_default(self):
        r = self.c(3, 5.0)
        self.assertEqual((r['stage'], r['base'], r['a'], r['cap']), (1, 2.0, 3.0, 3.0))

    def test_stage2_needs_10_trades_and_positive_net(self):
        r = self.c(10, 1.0)
        self.assertEqual((r['stage'], r['base'], r['a'], r['cap']), (2, 4.0, 5.0, 5.0))
        self.assertEqual(self.c(9, 1.0)['stage'], 1)
        self.assertEqual(self.c(12, 0.0)['stage'], 1)            # 最终结果 ≤ 0
        self.assertEqual(self.c(12, -3.0)['stage'], 1)
        self.assertEqual(self.c(12, None)['stage'], 1)           # 结果不可用

    def test_drawdown_steps_down(self):
        r = self.c(12, 1.0, eq=80.0, peak=100.0)                 # 第二阶段， 回撤 20%
        self.assertEqual((r['stage'], r['base'], r['a'], r['stepped_down']), (1, 2.0, 3.0, True))
        r = self.c(12, 1.0, eq=86.0, peak=100.0)                 # 14% - 没有减少
        self.assertEqual((r['stage'], r['base']), (2, 4.0))
        r = self.c(2, None, eq=80.0, peak=100.0)                 # 第一阶段 → 1%
        self.assertEqual((r['fallback'], r['base'], r['a']), (True, 1.0, 1.0))

    def test_unknown_peak_does_not_step_down(self):
        self.assertFalse(self.c(2, None, eq=80.0, peak=None)['fallback'])


class SignalRiskTests(unittest.TestCase):
    def test_stage1_base_and_grade_a_with_80_equity(self):
        a = acct(equity=80.0, closed_trades=3, peak_equity=80.0)
        with grade('B'):
            (notes, rep), st, root = prep([row()], a)
        t = text(notes)
        self.assertIn('余额 $80.00 → 含费风险 $1.60 (2.00%)', t)
        self.assertIn('保证金 5×', t)
        self.assertIn('杠杆 5×', t)
        self.assertIn('风险阶段 1: 每笔 2%, A 级 3% (上限 3%)', t)
        with grade('A'):
            (notes, rep), st, root = prep([row()], a)
        t = text(notes)
        self.assertIn('含费风险 $2.40 (3.00%)', t)
        self.assertIn('杠杆 10×', t)

    def test_stage2_after_10_trades_with_net_profit(self):
        # 从 2026 年 12 月 13 日起，加上整个账户（包括手动交易）第 2 阶段不包括：需要加上交易 信号
        with grade('B'):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=10, peak_equity=80.0, net_pnl_since=1.0))
        self.assertIn('(2.00%)', text(notes))
        self.assertNotIn('风险阶段 2', text(notes))

    def test_stage2_not_entered_when_net_not_positive_or_unknown(self):
        for net in (-1.0, 0.0, None):
            with grade('A'):
                (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=15, peak_equity=80.0, net_pnl_since=net))
            self.assertIn('(3.00%)', text(notes))
            self.assertIn('暂不进入阶段 2', text(notes))

    def test_drawdown_from_stage1_falls_back_to_1pct(self):
        # 回撤 账户不再因手动交易而降级 (12/13/2026)
        with grade('A'):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=3, peak_equity=100.0))
        self.assertIn('(3.00%)', text(notes))
        self.assertNotIn('已降级为 1%', text(notes))

    def test_low_priority_and_b_transition_stay_1pct(self):
        r = row(strategy=VWAP_LP)
        r['frame'] = '15m'
        with grade('A'):
            (notes, rep), st, root = prep([r], acct(equity=80.0, closed_trades=12, peak_equity=80.0, net_pnl_since=5.0))
        self.assertIn('权重 0.5% 风险', text(notes))
        with grade('B'):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=12, peak_equity=80.0, net_pnl_since=5.0),
                                          settings=dict(S, only_a_signals=True), regime='TRANSITION')
        self.assertIn('(1.00%)', text(notes))
        self.assertIn('TRANSITION', text(notes))

    def test_streak_bonus_respects_stage_caps(self):
        s = dict(S, streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=True))
        with grade('B'), mock.patch.object(ps, 'streak_info', return_value={'active': True, 'n': 3}):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=3, peak_equity=80.0), settings=s)
            self.assertIn('(3.00%)', text(notes))                # 2% × 1.5 = 3% = 第一阶段上限
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=12, peak_equity=80.0, net_pnl_since=1.0), settings=s)
            self.assertIn('(3.00%)', text(notes))                # 第 1 阶段（不加 信号): 2% × 1.5 = 3% = 上限
        with grade('A'), mock.patch.object(ps, 'streak_info', return_value={'active': True, 'n': 3}):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=3, peak_equity=80.0), settings=s)
            self.assertIn('(3.00%)', text(notes))

    def test_no_account_numbers_in_public_files(self):
        with grade('B'):
            (notes, rep), st, root = prep([row()], acct(equity=137.5, closed_trades=12, peak_equity=150.0, net_pnl_since=4.25))
        with open(root + '/public_signals_latest.json', encoding='utf-8') as f:
            latest = f.read()
        for bad in ('137.5', '4.25', 'rs_info', '"rs"', '风险阶段'):
            self.assertNotIn(bad, latest)
        self.assertNotIn('net_pnl', json.dumps(st, default=str))


class ProtectionScaleTests(unittest.TestCase):
    def day(self, pnl_today, account_extra=None, settings=None):
        a = acct(**dict({'equity': 100.0, 'closed_trades': 3, 'peak_equity': 100.0, 'pnl_today': pnl_today}, **(account_extra or {})))
        with grade('B'):
            (notes, rep), st, root = prep([row()], a, settings=settings)
        sig = [n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]
        return sig

    def test_stage1_levels(self):
        # 每日账户结果现在包括手动交易和 风控保护 无影响（2026 年 12 月 13 日）：信号承担全部风险
        for pnl in (-1.0, -2.2, -3.4, -4.5, -6.5):
            sig = self.day(pnl)
            self.assertEqual(len(sig), 1, pnl)
            self.assertIn('(2.00%)', sig[0][1], pnl)

    def test_stage2_levels(self):
        ex = {'closed_trades': 12, 'net_pnl_since': 1.0}
        for pnl in (-3.0, -4.3, -9.0):
            self.assertEqual(len(self.day(pnl, ex)), 1, pnl)

    def test_override_still_disables_protection(self):
        s = dict(S, protection=dict(S['protection'], disabled_until='2099-01-01T00:00:00Z'))
        self.assertEqual(len(self.day(-9.0, settings=s)), 1)


class SettingsTests(unittest.TestCase):
    def test_defaults_and_flags(self):
        s = ps.load_settings()
        self.assertTrue(s['risk_stages']['enabled'])
        self.assertFalse(s['equity_tiers']['enabled'])
        self.assertFalse(s['early_full_risk']['enabled'])
        self.assertEqual(s['protection']['disabled_until'], '2026-12-12T00:00:00Z')
        self.assertEqual(s['low_priority_models'][VWAP_LP], 0.5)
        self.assertEqual(s['b_short_transition']['risk_cap_pct'], 1.0)
        self.assertEqual(s['leverage']['max_by_grade'], {'A': 10, 'B': 5, 'C': 5})


if __name__ == '__main__':
    unittest.main()
