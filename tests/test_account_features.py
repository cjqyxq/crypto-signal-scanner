"""Ручные сделки в разгоне/серии/защите, комиссии в размере позиции, наблюдение за открытыми позициями (без утечек данных счёта)."""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

import bingx_account as ba
import position_watch as pw
import public_signals as ps
import test_bingx_account as tba

NOW, H, DAY = tba.NOW, tba.H, tba.DAY
SINCE = ba.parse_date_ms('2026-12-10')


def tr(pnl, exit_t, r=None, closed=True):
    return {'sym': 'BTC', 'side': 'SHORT', 'closed': closed, 'exit_t': exit_t, 'pnl': pnl, 'r': r, 'entry_t': exit_t - H}


# ---------- 1. ручные сделки ----------
class ManualAccountingTests(unittest.TestCase):
    def test_manual_trades_count_by_pnl_sign_and_since_date(self):
        old = SINCE - DAY
        trades = [tr(5.0, old), tr(-1.0, SINCE + H), tr(2.0, SINCE + 2 * H), tr(0.0, SINCE + 3 * H), tr(3.0, SINCE + 4 * H, closed=False)]
        series, src = ps.result_series({'sent': {}}, trades, SINCE)
        self.assertEqual(src, 'account')
        self.assertEqual([(r, why) for _, r, why in series], [(-1.0, 'manual'), (1.0, 'manual')])    # до даты старта и нулевые не считаются

    def test_signal_matched_trade_uses_its_r(self):
        series, _ = ps.result_series({'sent': {}}, [tr(2.0, SINCE + H, r=1.7), tr(-1.0, SINCE + 2 * H)], SINCE)
        self.assertEqual([round(r, 2) for _, r, _ in series], [1.7, -1.0])

    def test_empty_account_history_does_not_fall_back_to_signals(self):
        sent = {'a': {'status': 'closed', 'r': 1.0, 'closed_ms': SINCE + H}}
        self.assertEqual(ps.result_series({'sent': sent}, [], SINCE), ([], 'account'))
        self.assertEqual(ps.result_series({'sent': sent}, None, SINCE)[1], 'signals')

    def test_win_streak_from_three_manual_wins(self):
        trades = [tr(1.0, SINCE + i * H) for i in range(1, 4)]
        series, _ = ps.result_series({'sent': {}}, trades, SINCE)
        self.assertEqual(ps.win_streak(series, ps.DEFAULTS['streak_boost']), 3)
        trades.append(tr(-0.5, SINCE + 5 * H))
        series, _ = ps.result_series({'sent': {}}, trades, SINCE)
        self.assertEqual(ps.win_streak(series, ps.DEFAULTS['streak_boost']), 0)

    def test_streak_info_active_from_manual_wins(self):
        s = dict(ps.DEFAULTS)
        pf = [tr(1.0, SINCE + i * H) for i in range(1, 4)]
        info = ps.streak_info({'sent': {}}, None, s, NOW, 0.0, None, False, pf)
        self.assertEqual((info['n'], info['active'], info['source']), (3, True, 'account'))

    def test_ramp_counts_account_trades_once_not_added_to_signals(self):
        st = {'sent': {f'x{i}': {'status': 'closed'} for i in range(4)}}              # те же сделки, что видит и счёт
        stage = ps.ramp_stage(st, ps.DEFAULTS, real_count=4)
        self.assertEqual((stage['count'], stage['source']), (4, 'account'))            # не 8
        self.assertEqual(st['ramp']['acct_count'], 4)

    def test_ramp_fallback_uses_persisted_counter_when_account_down(self):
        st = {'sent': {}}
        ps.ramp_stage(st, ps.DEFAULTS, real_count=6)
        stage = ps.ramp_stage(st, ps.DEFAULTS, real_count=None)
        self.assertEqual((stage['count'], stage['source']), (6, 'signals'))
        self.assertEqual(ps.ramp_stage(st, ps.DEFAULTS, real_count=10)['name'], 'full')

    def test_daily_protection_from_account_pnl_without_signals(self):
        # с 13.12.2026 ручной убыток по счёту защиту НЕ включает: считаются только сделки по отправленным сигналам
        it = tba.IntegrationTests()
        a = tba.acct(equity=194.0, pnl_today=-6.0, closed_trades=1)                     # ручной убыток: −3%
        (notes, rep), st, root, log = it.prep([tba.row()], a)
        self.assertEqual(len([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]), 1)
        self.assertNotIn('PROTECTION_STOP', [x['reason'] for x in rep['skips_this_run']])
        a = tba.acct(equity=196.0, pnl_today=-4.0, closed_trades=1)                     # ручной убыток −2%
        (notes, rep), st, root, log = it.prep([tba.row()], a)
        self.assertNotIn('Защита: риск ×0.5', notes[0][1])


# ---------- 2. комиссии ----------
class FeeSizingTests(unittest.TestCase):
    S = dict(ps.DEFAULTS, deposit_usd=100.0, risk_pct=2.0, max_leverage=10)

    def test_loss_at_stop_including_fees_equals_target_risk(self):
        for side, stop in (('SHORT', 103.0), ('LONG', 97.0)):
            z = ps.size_position(100.0, stop, side, self.S, None)
            n = z['notional']
            fees = n * 2 * 0.0005
            slip = n * 2 * 0.0005
            loss = n * 0.03 + fees + slip
            self.assertAlmostEqual(loss, 2.0, delta=0.01)                               # цель 2% от $100
            self.assertAlmostEqual(z['real_risk_usd'], 2.0, delta=0.01)
            self.assertAlmostEqual(z['price_risk_usd'] + z['cost_usd'], z['real_risk_usd'], places=6)

    def test_fees_configurable_and_reduce_position(self):
        base = ps.size_position(100.0, 103.0, 'SHORT', self.S, None)['notional']
        hi = dict(self.S, fees=dict(ps.DEFAULTS['fees'], taker_fee_pct=0.10, slippage_pct=0.10))
        self.assertLess(ps.size_position(100.0, 103.0, 'SHORT', hi, None)['notional'], base)
        none = dict(self.S, fees=dict(ps.DEFAULTS['fees'], taker_fee_pct=0.0, slippage_pct=0.0))
        self.assertAlmostEqual(ps.size_position(100.0, 103.0, 'SHORT', none, None)['notional'], 2.0 / 0.03, delta=0.01)

    def test_legacy_cost_pct_when_fees_disabled(self):
        off = dict(self.S, fees=dict(ps.DEFAULTS['fees'], enabled=False), cost_pct=0.5)
        self.assertAlmostEqual(ps.size_position(100.0, 103.0, 'SHORT', off, None)['notional'], 2.0 / (0.03 + 0.005), delta=0.01)

    def test_defaults(self):
        self.assertEqual(ps.DEFAULTS['fees'], {'enabled': True, 'taker_fee_pct': 0.05, 'slippage_pct': 0.05})

    def test_telegram_line_says_risk_with_fees(self):
        z = ps.size_position(100.0, 103.0, 'SHORT', self.S, None)
        line = ps.sizing_line(z, self.S, 'DOGE', None, z['margins'])
        self.assertIn('риск с комиссией $2.00 (2.00%)', line)
        self.assertIn('[стоп $', line)
        self.assertIn('+ ком. $', line)


# ---------- 3. наблюдение за позициями ----------
def pos(**kw):
    p = {'sym': 'BTC', 'side': 'SHORT', 'entry': 100.0, 'qty': 1.0, 'notional': 100.0, 'upnl': 0.0, 'lev': 5.0, 'liq': 120.0,
         'mark': 99.0, 'pid': 'P1', 'opened': NOW - 30 * 60_000, 'raw_symbol': 'BTC-USDT'}
    p.update(kw)
    return p


def stop_order(price=102.0, **kw):
    o = {'sym': 'BTC', 'side': 'BUY', 'pos_side': 'SHORT', 'type': 'STOP_MARKET', 'stop': price}
    o.update(kw)
    return o


def account(positions, orders):
    return {'ok': True, 'positions': positions, 'open_orders': orders, 'parts': {}}


ENV = {'BINGX_SECRET_KEY': 'SECRET_zyxwvu987654'}


def run(state, acct, now=NOW, cfg=None, fetch=None, sent=None):
    settings = {'position_watch': cfg or {}}
    return pw.run(state, acct, settings, fetch or (lambda *a, **k: {'data': {'price': '99'}}), ENV, now, sent)


class ConditionTests(unittest.TestCase):
    def conds(self, p, price, stop, has_stop, **cfg):
        return [c for c, _ in pw.conditions(p, price, stop, has_stop, dict(pw.DEFAULT, **cfg), age_min=30)]

    def test_no_stop(self):
        self.assertEqual(self.conds(pos(), 99.0, None, False), ['no_stop'])
        self.assertEqual(self.conds(pos(), 99.0, 102.0, True), [])
        self.assertEqual(self.conds(pos(), 99.0, None, None), [])                      # ордера недоступны — не утверждаем

    def test_leverage_over_10(self):
        self.assertEqual(self.conds(pos(lev=11.0), 99.0, 102.0, True), ['lev'])
        self.assertEqual(self.conds(pos(lev=10.0), 99.0, 102.0, True), [])
        self.assertEqual(self.conds(pos(lev=20.0), 99.0, 102.0, True, max_leverage=25), [])

    def test_plus_1r_short_and_long(self):
        self.assertEqual(self.conds(pos(), 98.0, 102.0, True), ['plus_1r'])            # R=2 -> цель 98
        self.assertEqual(self.conds(pos(), 98.5, 102.0, True), [])
        lp = pos(side='LONG', entry=100.0, liq=80.0)
        self.assertEqual(self.conds(lp, 102.0, 98.0, True), ['plus_1r'])
        self.assertEqual(self.conds(lp, 101.0, 98.0, True), [])

    def test_plus_1r_text_and_no_alert_when_stop_already_at_breakeven(self):
        texts = [t for c, t in pw.conditions(pos(), 97.0, 102.0, True, dict(pw.DEFAULT), 30)]
        self.assertIn('Закрыть 50% и перенести стоп в безубыток', texts[0])
        self.assertEqual(self.conds(pos(), 90.0, 100.0, True), [])                      # стоп в БУ -> R не определён

    def test_near_liquidation_30_percent(self):
        p = pos(side='SHORT', entry=100.0, liq=120.0)                                  # путь 20, порог 6 -> цена >= 114
        self.assertEqual(self.conds(p, 113.0, 125.0, True), [])
        self.assertEqual(self.conds(p, 114.5, 125.0, True), ['near_liq'])
        lp = pos(side='LONG', entry=100.0, liq=80.0)
        self.assertEqual(self.conds(lp, 85.0, 70.0, True), ['near_liq'])
        self.assertEqual(self.conds(lp, 90.0, 70.0, True), [])

    def test_young_position_not_flagged_for_missing_stop(self):
        c = [c for c, _ in pw.conditions(pos(), 99.0, None, False, dict(pw.DEFAULT), age_min=1)]
        self.assertEqual(c, [])


class StopLookupTests(unittest.TestCase):
    def test_stop_for(self):
        self.assertEqual(pw.stop_for(pos(), [stop_order(102.0)]), (102.0, True))
        self.assertEqual(pw.stop_for(pos(), [stop_order(102.0, type='TAKE_PROFIT_MARKET')]), (None, False))
        self.assertEqual(pw.stop_for(pos(), [stop_order(102.0, sym='ETH')]), (None, False))
        self.assertEqual(pw.stop_for(pos(), [stop_order(100.0)]), (None, True))        # стоп в безубытке
        self.assertEqual(pw.stop_for(pos(), None), (None, None))
        self.assertEqual(pw.stop_for(pos(), [stop_order(None, type='TRAILING_STOP_MARKET')]), (None, True))

    def test_signal_stop_fallback_only_when_no_stop_order(self):
        sent = {'s1': {'symbol': 'BTC', 'side': 'SHORT', 'entry': 100.2, 'stop': 103.0, 'ts': NOW - H}}
        self.assertEqual(pw.signal_stop(pos(), sent, NOW), 103.0)
        self.assertIsNone(pw.signal_stop(pos(), {'s1': dict(sent['s1'], symbol='ETH')}, NOW))
        self.assertIsNone(pw.signal_stop(pos(entry=120.0), sent, NOW))


class RunTests(unittest.TestCase):
    def test_alerts_once_per_position_and_condition(self):
        state = {}
        a = account([pos(lev=15.0)], [])                                               # нет стопа + плечо 15
        notes, info = run(state, a)
        self.assertEqual((info['positions_checked'], info['alerts']), (1, 2))
        self.assertTrue(all(k.startswith('PRIVATE:POSWATCH:') for k, _ in notes))
        notes, info = run(state, a, now=NOW + 15 * 60_000)
        self.assertEqual(info['alerts'], 0)                                            # дедуп
        # новое условие у той же позиции -> только оно
        a2 = account([pos(lev=15.0, mark=97.0)], [stop_order(102.0)])
        notes, info = run(state, a2, now=NOW + 30 * 60_000)
        self.assertEqual(sorted(t.split(':')[0].split()[0] for _, t in notes), ['✅'])  # +1R
        # другая позиция (другой pid) -> алерты заново
        a3 = account([pos(pid='P2', lev=15.0)], [])
        notes, info = run(state, a3, now=NOW + 45 * 60_000)
        self.assertEqual(info['alerts'], 2)

    def test_daily_cap_and_next_day_resume(self):
        state = {}
        a = account([pos(pid=f'P{i}', sym=f'C{i}') for i in range(5)], [])           # 5 позиций без стопа
        notes, info = run(state, a, cfg={'max_alerts_per_day': 3})
        self.assertEqual(info['alerts'], 3)
        notes, info = run(state, a, now=NOW + 15 * 60_000, cfg={'max_alerts_per_day': 3})
        self.assertEqual(info['alerts'], 0)                                            # лимит суток исчерпан
        notes, info = run(state, a, now=NOW + DAY, cfg={'max_alerts_per_day': 3})
        self.assertEqual(info['alerts'], 2)                                            # остаток — на следующие сутки

    def test_orders_unavailable_no_false_no_stop(self):
        notes, info = run({}, account([pos()], None))
        self.assertEqual(info['alerts'], 0)
        self.assertEqual(info['orders'], 'n/a')

    def test_price_fetched_when_mark_missing(self):
        calls = []

        def fetch(url, params=None):
            calls.append((url, params))
            return {'code': 0, 'data': {'symbol': 'BTC-USDT', 'price': '97.5'}}
        notes, info = run({}, account([pos(mark=None)], [stop_order(102.0)]), fetch=fetch)
        self.assertEqual(info['alerts'], 1)
        self.assertEqual(sum(1 for u, _ in calls if u.endswith('/quote/price')), 1)   # + возможно публичные свечи для трейлинг-подсказки
        self.assertTrue(all('/quote/' in u for u, _ in calls))

    def test_disabled_or_account_down(self):
        self.assertEqual(run({}, account([pos()], []), cfg={'enabled': False})[1]['positions_checked'], 0)
        self.assertEqual(run({}, {'ok': False}, cfg={})[1]['positions_checked'], 0)
        self.assertEqual(run({}, None)[1]['positions_checked'], 0)

    def test_state_has_no_account_data(self):
        state = {}
        a = account([pos(sym='BTC', pid='SECRETPID123', entry=98765.4321, lev=15.0, opened=NOW - 1000 * 60_000)], [])
        run(state, a)
        blob = json.dumps(state)
        for forbidden in ('BTC', 'SECRETPID123', '98765', 'SHORT', 'POSWATCH', '15.0'):
            self.assertNotIn(forbidden, blob)
        self.assertEqual(set(state['public_signals']['pos_watch']), {'seen', 'day', 'n'})
        self.assertEqual(len(state['public_signals']['pos_watch']['seen']), pw.SEEN_LEN)         # постоянная длина
        run(state, account([pos(pid='X2', lev=20.0)], []))
        self.assertEqual(len(state['public_signals']['pos_watch']['seen']), pw.SEEN_LEN)

    def test_secret_not_in_state_or_keys(self):
        state = {}
        notes, _ = run(state, account([pos()], []))
        blob = json.dumps(state) + json.dumps([k for k, _ in notes])
        self.assertNotIn(ENV['BINGX_SECRET_KEY'], blob)
        self.assertNotIn('BTC', json.dumps([k for k, _ in notes]))


class SnapshotOrdersTests(unittest.TestCase):
    class Client(tba.FakeClient):
        def get(self, path, params=None):
            if path.endswith('/openOrders'):
                self.paths.append(path)
                ba.check_request('GET', path)
                if path in self.fail:
                    raise ba.AccountError('api_100004')
                return {'orders': [{'symbol': 'DOGE-USDT', 'side': 'BUY', 'positionSide': 'SHORT', 'type': 'STOP_MARKET',
                                    'stopPrice': '0.2'}]}
            if path.endswith('/positions'):
                self.paths.append(path)
                return [{'symbol': 'DOGE-USDT', 'positionAmt': '-10', 'avgPrice': '0.15', 'leverage': 12, 'liquidationPrice': 0.19,
                         'positionId': '77', 'createTime': NOW - 5 * 60_000, 'positionSide': 'SHORT', 'unrealizedProfit': '0.1'}]
            return super().get(path, params)

    def test_orders_fetched_via_allowlisted_get_and_parsed(self):
        c = self.Client()
        s = ba.snapshot(dict(tba.CFG, watch_orders=True), {}, NOW, client=c, sleep=lambda x: None)
        self.assertIn('/openApi/swap/v2/trade/openOrders', c.paths)
        self.assertEqual(s['open_orders'], [{'sym': 'DOGE', 'side': 'BUY', 'pos_side': 'SHORT', 'type': 'STOP_MARKET', 'stop': 0.2}])
        p = s['positions'][0]
        self.assertEqual((p['lev'], p['liq'], p['pid']), (12.0, 0.19, '77'))

    def test_not_fetched_without_flag_or_positions(self):
        c = self.Client()
        ba.snapshot(tba.CFG, {}, NOW, client=c, sleep=lambda x: None)
        self.assertNotIn('/openApi/swap/v2/trade/openOrders', c.paths)

    def test_orders_failure_is_partial_not_fatal(self):
        c = self.Client(fail=('/openApi/swap/v2/trade/openOrders',))
        s = ba.snapshot(dict(tba.CFG, watch_orders=True), {}, NOW, client=c, sleep=lambda x: None)
        self.assertTrue(s['ok'])
        self.assertIsNone(s['open_orders'])
        self.assertEqual(s['parts']['orders'], 'api_100004')
        self.assertIn('orders: api_100004', ba.status_line(s))

    def test_open_orders_path_allowed_trading_paths_still_blocked(self):
        self.assertTrue(ba.check_request('GET', '/openApi/swap/v2/trade/openOrders'))
        for p in ('/openApi/swap/v2/trade/order', '/openApi/swap/v2/trade/cancelAllOpenOrders', '/openApi/swap/v2/trade/closeAllPositions'):
            with self.assertRaises(ba.GuardError):
                ba.check_request('GET', p)
        with self.assertRaises(ba.GuardError):
            ba.check_request('POST', '/openApi/swap/v2/trade/openOrders')


class WiringTests(unittest.TestCase):
    def test_scanner_logs_only_counters(self):
        import inspect
        import scanner
        src = inspect.getsource(scanner)
        self.assertIn("position_watch: positions_checked={_pw_info['positions_checked']} alerts={_pw_info['alerts']}", src)

    def test_default_settings_present(self):
        c = ps.DEFAULTS['position_watch']
        self.assertEqual((c['enabled'], c['max_leverage'], c['r_multiple'], c['liq_proximity'], c['max_alerts_per_day']),
                         (True, 10.0, 1.0, 0.3, 6))


if __name__ == '__main__':
    unittest.main()
