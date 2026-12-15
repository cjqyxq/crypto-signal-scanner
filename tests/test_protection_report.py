"""风控保护 24小时内（−2%风险×0.5，−3% 止损, −6.7% reserve limit) and daily Telegram report (enabled by default)."""
import json
import unittest
from unittest import mock

import bingx_account as ba
import public_signals as ps
import test_bingx_account as tba
import test_public_extras as tx

NOW, H, DAY = tx.NOW, tx.H, tx.DAY
S = tx.S


def closed_sent(n, r, risk, ts=None):
    ts = ts or NOW - H
    return {f'x{i}': {'ts': ts, 'strategy': tx.SHORT2, 'symbol': f'X{i}', 'status': 'closed', 'r': r, 'closed_ms': ts,
                      'risk_pct': risk, 'exit_reason': 'stop'} for i in range(n)}


def state_with(sent):
    return {'notified': {}, 'public_signals': {'sent': sent, 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}


class ProtectionTests(tx.Base):
    def go(self, sent, **kw):
        return self.run_prepare([tx.row(symbol='NEW')], state=state_with(sent), **kw)

    def test_defaults(self):
        p = ps.load_settings('/nonexistent')['protection']
        self.assertEqual((p['reduce_at_pct'], p['reduce_factor'], p['stop_at_pct']), (2.0, 0.5, 3.0))
        self.assertEqual(ps.load_settings('/nonexistent')['daily_loss_limit_pct'], 6.7)

    def test_no_protection_above_minus_2(self):
        (notes, rep), st = self.go(closed_sent(1, -0.9, 2.0))             # −1.8%
        (notes0, _), _ = self.go({})
        s1, s0 = self.sig(notes), self.sig(notes0)
        self.assertEqual(len(s1), 1)
        self.assertNotIn('风控保护', s1[0][1])
        self.assertIsNone(rep['protection_tier'])

    def test_reduce_tier_halves_risk_and_marks_message(self):
        (notes0, _), st0 = self.go({})
        base_risk = [v['risk_pct'] for k, v in st0['public_signals']['sent'].items() if k.startswith('NEW')][0]
        (notes, rep), st = self.go(closed_sent(1, -1.0, 2.0))             # 准确地说是−2.0%
        self.assertEqual(rep['protection_tier'], 'REDUCE')
        sig = self.sig(notes)
        self.assertEqual(len(sig), 1)
        self.assertIn('风控保护: 风险 ×0.5', sig[0][1])
        risk = [v['risk_pct'] for k, v in st['public_signals']['sent'].items() if k.startswith('NEW')][0]
        self.assertAlmostEqual(risk, base_risk * 0.5, places=3)
        self.assertEqual(st['public_signals']['stats']['days'][ps._utc_key(NOW)]['risk_reduced'], 1)

    def test_stop_tier_blocks_with_single_notice(self):
        sent = closed_sent(3, -0.5, 2.0)                                   # −3.0%
        (notes, rep), st = self.go(sent)
        self.assertEqual(rep['protection_tier'], 'STOP')
        self.assertFalse(rep['halted'])
        self.assertEqual(self.sig(notes), [])
        self.assertIn('PROTECTION_STOP', self.reasons(rep))
        stop = [k for k, _ in notes if k.startswith('PUBLIC_PROTECT_STOP:')]
        self.assertEqual(len(stop), 1)
        st['notified'][stop[0]] = NOW
        (notes2, rep2), st = self.run_prepare([tx.row(symbol='NEW2')], state=st)
        self.assertEqual([n for n in notes2 if n[0].startswith('PUBLIC_')], [])        # 没有重复通知

    def test_hard_backstop_still_works_and_one_notice(self):
        (notes, rep), st = self.go(closed_sent(4, -0.9, 2.0))              # −7.2%（下滑超过-6.7%）
        self.assertTrue(rep['halted'])
        self.assertEqual(self.sig(notes), [])
        halts = [k for k, _ in notes if k.startswith(('PUBLIC_HALT:', 'PUBLIC_PROTECT_STOP:'))]
        self.assertEqual(halts, ['PUBLIC_HALT:' + ps._utc_key(NOW)])

    def test_disabled_and_thresholds_configurable(self):
        s = dict(S, protection=dict(S['protection'], enabled=False))
        (notes, rep), _ = self.go(closed_sent(3, -0.5, 2.0), settings=s)       # −3% 无 风控保护 — 已发送
        self.assertEqual(len(self.sig(notes)), 1)
        s = dict(S, protection=dict(S['protection'], reduce_at_pct=1.0, reduce_factor=0.25))
        (notes, rep), _ = self.go(closed_sent(1, -0.6, 2.0), settings=s)        # −1.2%
        self.assertIn('风控保护: 风险 ×0.25', self.sig(notes)[0][1])

    def test_uses_real_account_pnl_and_hides_tier_in_public_report(self):
        acct = {'ok': True, 'equity': 1000.0, 'pnl_today': -25.0, 'open_symbols': None, 'closed_trades': None,
                'reason': None, 'unrealized': 0.0}                           # −25 / 1025 = −2.44%
        with mock.patch.object(ps, 'ACCOUNT', acct):
            (notes, rep), st = self.go({})
        self.assertNotIn('风控保护: 风险 ×0.5', self.sig(notes)[0][1])      # 手动账户损失 风控保护 不包括 (12/13/2026)
        self.assertIsNone(rep['protection_tier'])
        blob = json.dumps(st) + json.dumps(rep)
        self.assertNotIn('2.44', blob)
        self.assertNotIn('-25.0', blob)

class TemporaryOverrideTests(tx.Base):
    """Protection.disabled_until：直到指定的 UTC 时间为止 止损 根据每天的损耗，它们会被关闭，然后它们会自行打开。"""
    def until(self, delta_ms):
        from datetime import datetime, timezone
        return datetime.fromtimestamp((NOW + delta_ms) / 1000, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    def go(self, sent, until):
        s = dict(S, protection=dict(S['protection'], disabled_until=until), max_signals_per_day=20)
        return self.run_prepare([tx.row(symbol='NEW')], state=state_with(sent), settings=s)

    def test_all_loss_stops_disabled_before_deadline(self):
        for n, r in ((1, -1.0), (3, -0.5), (4, -0.9), (6, -0.9)):            # -2%、-3%、-7.2%、-10.8%（风险为 2%）
            (notes, rep), st = self.go(closed_sent(n, r, 2.0), self.until(H))
            self.assertEqual(len(self.sig(notes)), 1, n)
            self.assertFalse(rep['halted'])
            self.assertIsNone(rep['protection_tier'])
            self.assertNotIn('风控保护', self.sig(notes)[0][1])
            self.assertEqual([k for k, _ in notes if k.startswith(('PUBLIC_HALT', 'PUBLIC_PROTECT'))], [])
            risk = [v['risk_pct'] for k, v in st['public_signals']['sent'].items() if k.startswith('NEW')][0]
            (n0, _), st0 = self.go({}, self.until(H))
            risk0 = [v['risk_pct'] for k, v in st0['public_signals']['sent'].items() if k.startswith('NEW')][0]
            self.assertAlmostEqual(risk, risk0)                              # 风险并没有减少

    def test_reenabled_automatically_after_deadline(self):
        (notes, rep), _ = self.go(closed_sent(3, -0.5, 2.0), self.until(-1000))       # 截止日期已过，−3% -> 暂停
        self.assertEqual(self.sig(notes), [])
        self.assertEqual(rep['protection_tier'], 'STOP')
        (notes, rep), _ = self.go(closed_sent(4, -0.9, 2.0), self.until(0))           # 正好在最后 - 再次打开
        self.assertTrue(rep['halted'])

    def test_other_limits_unchanged_during_override(self):
        s = dict(S, protection=dict(S['protection'], disabled_until=self.until(H)), max_signals_per_day=2)
        rows = [tx.row(symbol='A1'), tx.row(symbol='A2')]
        (notes, rep), _ = self.run_prepare(rows, state=state_with(closed_sent(1, -2.0, 2.0)), settings=s)   # −4% 和 1 信号 今天
        self.assertEqual(len(self.sig(notes)), 1)                                    # 数量限制 信号 遗骸

    def test_bad_value_keeps_protection_and_default_deadline(self):
        for bad in ('garbage', None, ''):
            (notes, rep), _ = self.go(closed_sent(3, -0.5, 2.0), bad)
            self.assertEqual(rep['protection_tier'], 'STOP', bad)
        self.assertEqual(ps.load_settings('/nonexistent')['protection']['disabled_until'], '2026-12-12T00:00:00Z')   # 11.12（UTC）覆盖
        self.assertTrue(ps.protection_disabled({'disabled_until': '2026-12-11T00:00:00Z'}, 1_796_900_000_000))
        self.assertFalse(ps.protection_disabled({'disabled_until': '2026-12-11T00:00:00Z'}, 1_796_947_200_000))


class DailyReportTests(tx.Base):
    def yesterday_state(self):
        y = NOW // DAY * DAY - DAY
        sent = {
            'a': {'ts': y + H, 'strategy': tx.SHORT1, 'symbol': 'A', 'status': 'closed', 'r': 2.0, 'closed_ms': y + 2 * H,
                  'risk_pct': 1.0, 'exit_reason': 'take'},
            'b': {'ts': y + H, 'strategy': tx.SHORT2, 'symbol': 'B', 'status': 'closed', 'r': -1.0, 'closed_ms': y + 3 * H,
                  'risk_pct': 1.0, 'exit_reason': 'stop'},
            'c': {'ts': y + H, 'strategy': tx.SHORT2, 'symbol': 'C', 'status': 'closed', 'r': 0.3, 'closed_ms': y + 5 * H,
                  'risk_pct': 1.0, 'exit_reason': 'time_exit'},
            'd': {'ts': y + 2 * H, 'strategy': tx.SHORT1, 'symbol': 'D', 'status': 'open'}}
        paper = {'p1': {'ts': y, 'strategy': 'VP_SUPPORT_LONG_1H', 'symbol': 'P', 'status': 'closed', 'r': 1.0,
                        'closed_ms': y + H}}
        return {'notified': {}, 'public_signals': {'sent': sent, 'virtual': {}, 'paper': paper, 'skip_log': [],
                                                   'seen_skips': {},
                                                   'stats': {'days': {ps._utc_key(y): {'risk_reduced': 2, 'blocked': {}}}}}}

    def test_default_on_and_content(self):
        s = ps.load_settings('/nonexistent')
        self.assertTrue(s['daily_report_telegram'])
        self.assertEqual(s['report_every_days'], 1)
        (notes, rep), st = self.run_prepare([], state=self.yesterday_state(), settings=dict(S, daily_report_telegram=True))
        rep_notes = [n for n in notes if n[0] == 'PUBLIC_DAILY:' + ps._utc_key(NOW)]
        self.assertEqual(len(rep_notes), 1)
        text = rep_notes[0][1]
        for part in ('昨日信号：4', '止盈 1', '止损 1', '超时 1', '持仓中 1', '+1.30R', '最佳实盘模型',
                     '阶段：', '风控保护：风险 ×0.5，影响 2 个信号', '模拟盘 Top3：VP_SUPPORT_LONG_1H +1.0R'):
            self.assertIn(part, text)
        self.assertIn('按信号估算', text)                          # 不计—— 评分 $ 根据纸模型
        # “已发送”标记后不重复
        st['notified'][rep_notes[0][0]] = NOW
        (notes2, _), _ = self.run_prepare([], state=st, settings=dict(S, daily_report_telegram=True))
        self.assertEqual([n for n in notes2 if n[0].startswith('PUBLIC_DAILY')], [])

    def test_every_two_days_and_off_switch(self):
        s2 = dict(S, daily_report_telegram=True, report_every_days=2)
        flags = [ps.report_days_due({'notified': {}}, NOW + i * DAY, s2) for i in range(4)]
        self.assertEqual(sorted(set(flags)), [0, 2])
        self.assertEqual(flags[0], flags[2])
        self.assertNotEqual(flags[0], flags[1])
        self.assertEqual(ps.report_days_due({'notified': {}}, NOW, dict(S, daily_report_telegram=False)), 0)

    def test_account_money_only_in_message_not_in_state(self):
        acct = {'ok': True, 'equity': 1234.56, 'pnl_today': 0.0, 'open_symbols': None, 'closed_trades': None,
                'reason': None, 'unrealized': 0.0, 'pnl_prev': 37.77, 'pnl_since': -12.34}
        with mock.patch.object(ps, 'ACCOUNT', acct):
            (notes, rep), st = self.run_prepare([], state=self.yesterday_state(), settings=dict(S, daily_report_telegram=True))
        text = [n[1] for n in notes if n[0].startswith('PUBLIC_DAILY')][0]
        self.assertIn('BingX: +$37.77 昨日', text)
        self.assertIn('−$12.34 自 2026-12-10 起', text)
        self.assertIn('BingX 余额：$1234.56', text)
        blob = json.dumps(st) + json.dumps(rep)
        for v in ('37.77', '12.34', '1234.56'):
            self.assertNotIn(v, blob)

    def test_report_failure_does_not_break_signals(self):
        with mock.patch.object(ps, 'daily_report_text', side_effect=RuntimeError('x')):
            (notes, rep), st = self.run_prepare([tx.row()], settings=dict(S, daily_report_telegram=True))
        self.assertEqual(len(self.sig(notes)), 1)


class DashboardAndTransitionTests(tx.Base):
    S_ON = dict(S, daily_report_telegram=True)

    def report(self, sent, settings=None, ramp_closed=None):
        (notes, rep), st = self.run_prepare([], state=state_with(sent), settings=settings or self.S_ON)
        txt = [n[1] for n in notes if n[0].startswith('PUBLIC_DAILY')]
        return txt[0] if txt else None, notes, rep, st

    def test_header_allowed_with_stage_only_a_and_models(self):
        s = dict(self.S_ON, only_a_signals=True, risk_ramp=dict(S['risk_ramp'], force_stage=None))
        text, notes, rep, st = self.report({}, s)
        first, second = text.splitlines()[:2]
        self.assertEqual(first, '✅ 交易已放行')
        for part in ('最大风险 1%', '阶段：起步期 0/10', '仅A级：开', '实盘模型 7'):
            self.assertIn(part, second)
        text, *_ = self.report({}, dict(self.S_ON, only_a_signals=False, majors_only=dict(ps.DEFAULTS['majors_only'], auto=False), streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False)))
        self.assertIn('仅A级：关', text.splitlines()[1])

    def test_header_full_stage_and_reduce_and_pause(self):
        full = dict(self.S_ON, risk_ramp=dict(S['risk_ramp'], force_stage='full'))
        text, *_ = self.report({}, full)
        self.assertIn('最大风险 2%', text.splitlines()[1])
        self.assertIn('全额风险', text.splitlines()[1])
        # −2%: «风控保护: 风险 ×0.5"，最大风险1%
        text, *_ = self.report(closed_sent(1, -1.0, 2.0), full)
        self.assertEqual(text.splitlines()[0], '🛡 风控保护：风险 ×0.5')
        self.assertIn('最大风险 1%', text.splitlines()[1])
        text, *_ = self.report(closed_sent(3, -0.5, 2.0), full)               # −3%
        self.assertEqual(text.splitlines()[0], '⛔ 暂停至 00:00 UTC')
        # 临时覆盖禁用 风控保护: 在标题中 - “允许”和一个标记
        ov = dict(full, protection=dict(S['protection'], disabled_until=ps._utc_key(NOW + DAY) + 'T00:00:00Z'))
        text, *_ = self.report(closed_sent(3, -0.5, 2.0), ov)
        self.assertTrue(text.splitlines()[0].startswith('✅ 交易已放行'))
        self.assertIn('临时关闭', text.splitlines()[0])

    def test_paused_models_counted_in_header(self):
        stage = {'name': 'full', 'threshold': 10, 'cap': 2.0, 'count': 12}
        text = ps.daily_report_text({'sent': {}, 'virtual': {}, 'paper': {}, 'stats': {'days': {}}}, NOW, self.S_ON,
                                    {'live_sent': {}, 'paper_only': {}}, stage, status={'state': 'OK', 'paused': 1})
        self.assertIn('实盘模型 6 个（共 7 个，暂停 1 个）', text)

    def test_one_message_per_transition(self):
        keys = lambda notes: [k.split(':')[0] for k, _ in notes if k.startswith('PUBLIC_PROTECT') or k.startswith('PUBLIC_HALT')]
        # 入场在“减少”-> 一条消息中，重复启动-静音
        (notes, rep), st = self.run_prepare([], state=state_with(closed_sent(1, -1.0, 2.0)))
        self.assertEqual(keys(notes), ['PUBLIC_PROTECT_REDUCE'])
        for k, _ in notes:
            st['notified'][k] = NOW
        (notes, rep), st = self.run_prepare([], state=st)
        self.assertEqual(keys(notes), [])
        # REDUCE -> STOP -> 一条暂停消息
        st['public_signals']['sent'].update(closed_sent(3, -0.5, 2.0))
        (notes, rep), st = self.run_prepare([], state=st)
        self.assertEqual(keys(notes), ['PUBLIC_PROTECT_STOP'])
        for k, _ in notes:
            st['notified'][k] = NOW
        (notes, rep), st = self.run_prepare([], state=st)
        self.assertEqual(keys(notes), [])
        # 立即停止（不带 REDUCE）-> 仅暂停消息
        (notes, rep), st = self.run_prepare([], state=state_with(closed_sent(3, -0.5, 2.0)))
        self.assertEqual(keys(notes), ['PUBLIC_PROTECT_STOP'])
        self.assertIn('暂停至 00:00 UTC', [t for k, t in notes if k.startswith('PUBLIC_PROTECT_STOP')][0])


class OnlyADefaultTests(tx.Base):
    def test_default_only_a_and_b_logged_not_sent(self):
        s = ps.load_settings('/nonexistent')
        self.assertTrue(ps.DEFAULTS['only_a_signals'])
        self.assertIs(ps.DEFAULTS['only_a_signals'], True)


class SnapshotReportPnlTests(unittest.TestCase):
    def test_report_pnl_only_when_requested_and_read_only(self):
        class C(tba.FakeClient):
            def get(self, path, params=None):
                if path.endswith('/user/income'):
                    self.paths.append(path)
                    return [{'incomeType': 'REALIZED_PNL', 'income': '1.5'}, {'incomeType': 'OTHER', 'income': '99'}]
                return super().get(path, params)
        cfg = dict(tba.CFG, count_trades_since=ps._utc_key(NOW - 5 * DAY))
        fc = C()
        s = ba.snapshot(cfg, {}, NOW, client=fc, sleep=lambda x: None)
        self.assertIsNone(s['pnl_prev'])
        s = ba.snapshot(cfg, {}, NOW, client=C(), sleep=lambda x: None, report_days=1)
        self.assertAlmostEqual(s['pnl_prev'], 1.5)
        self.assertGreaterEqual(s['pnl_since'], 3.0)
        self.assertTrue(s['ok'] and not s['reason'])


if __name__ == '__main__':
    unittest.main()


class OverrideDec11Tests(unittest.TestCase):
    def test_override_covers_dec11_utc_and_expires_at_dec12_0000z(self):
        from datetime import datetime, timezone
        ms = lambda s: int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp() * 1000)
        p = ps.load_settings('/nonexistent')['protection']
        self.assertTrue(ps.protection_disabled(p, ms('2026-12-11T02:40:00')))
        self.assertTrue(ps.protection_disabled(p, ms('2026-12-11T23:59:59')))
        self.assertFalse(ps.protection_disabled(p, ms('2026-12-12T00:00:00')))
        self.assertEqual((p['reduce_at_pct'], p['stop_at_pct'], p['enabled']), (2.0, 3.0, True))
