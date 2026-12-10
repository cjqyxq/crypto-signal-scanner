import unittest
from unittest import mock

import public_signals as ps

H = 3_600_000
H4 = 4 * H
NOW = 1_800_000_000_000 // DAY * DAY + 10 * H if (DAY := ps.DAY_MS) else 0
S = dict(ps.DEFAULTS)


def row(strategy='OI_PRICE_EXPANSION_PROXY_SHORT_1H', ref=100.0, stop=103.0, take=94.0, symbol='DOGE', rid=None,
        status='pending', side='SHORT'):
    sig = NOW - 2 * H
    return {'id': rid or f'{symbol}:1h:{strategy}:{sig}', 'symbol': symbol, 'frame': '1h', 'strategy': strategy,
            'side': side, 'signal_open_ms': sig, 'reference_close': ref, 'stop': stop, 'take': take,
            'status': status, 'earliest_entry_ms': NOW + H, 'registered_at_ms': NOW - 600_000}


def downtrend_market(n=80, step=-0.01):
    start = (NOW // H4) * H4 - n * H4
    bars, price = [], 100.0
    for i in range(n):
        price *= 1 + step
        bars.append({'t': start + i * H4, 'c': price, 'o': price, 'h': price, 'l': price, 'v': 1})
    return {('BTC', '4h'): bars}


class SizingTests(unittest.TestCase):
    def test_basic_sizing_matches_formula(self):
        z = ps.size_position(100.0, 103.0, 'SHORT', S, None)
        self.assertIsNone(z['skip'])
        self.assertAlmostEqual(z['risk_usd'], 1.6)
        self.assertAlmostEqual(z['notional'], 1.6 / (0.03 + 0.002), places=1)
        self.assertAlmostEqual(z['margins'][5], z['notional'] / 5, places=1)
        self.assertAlmostEqual(z['margins'][10], z['notional'] / 10, places=1)

    def test_over_max_leverage_is_skipped(self):
        z = ps.size_position(100.0, 100.5, 'SHORT', dict(S, risk_pct=10), None)   # риск 10% и узкий стоп -> ~14x
        self.assertEqual(z['skip'], 'NEEDS_OVER_MAX_LEVERAGE')

    def test_leverage_warning_when_margin_exceeds_deposit(self):
        z = ps.size_position(100.0, 101.0, 'SHORT', dict(S, risk_pct=10), None)   # ~8.3x нужно
        self.assertIsNone(z['skip'])
        self.assertIn(5, z['warn_leverage'])
        self.assertNotIn(10, z['warn_leverage'])

    def test_bingx_min_order_and_rounding(self):
        c = {'min_qty': 50.0, 'min_usdt': 2.0, 'qty_precision': 0}
        z = ps.size_position(1.0, 1.03, 'SHORT', S, c)       # ~50 монет -> ок по минимуму / округление вниз
        self.assertTrue(z['skip'] in (None, 'BELOW_BINGX_MIN'))
        c2 = {'min_qty': 1000.0, 'min_usdt': 2.0, 'qty_precision': 0}
        self.assertEqual(ps.size_position(1.0, 1.03, 'SHORT', S, c2)['skip'], 'BELOW_BINGX_MIN')
        c3 = {'min_qty': 0.001, 'min_usdt': 2.0, 'qty_precision': 3}
        z3 = ps.size_position(50000.0, 51500.0, 'SHORT', S, c3)
        self.assertIsNone(z3['skip'])
        self.assertEqual(round(z3['qty'], 3), z3['qty'])

    def test_wrong_side_stop(self):
        self.assertEqual(ps.size_position(100.0, 99.0, 'SHORT', S, None)['skip'], 'STOP_ON_WRONG_SIDE')

    def test_contract_map(self):
        m = ps.contract_map({'data': [{'symbol': 'DOGE-USDT', 'tradeMinQuantity': 42, 'tradeMinUSDT': 2,
                                       'quantityPrecision': 0}]})
        self.assertEqual(m['DOGE'], {'min_qty': 42.0, 'min_usdt': 2.0, 'qty_precision': 0})


class PrepareTests(unittest.TestCase):
    def run_prepare(self, rows, market=None, state=None, regime='DOWNTREND', settings=None, paper_extra=None, tmp='/tmp'):
        state = state if state is not None else {'notified': {}}
        paper = {'trades': rows + (paper_extra or [])}
        with mock.patch.object(ps, 'btc_regime', return_value=regime):
            out = ps.prepare(tmp, paper, {'trades': []}, state, market or {}, NOW, None, settings or S)
        return out, state

    def test_allowed_model_sends_message_with_sizing(self):
        (notes, rep), st = self.run_prepare([row()])
        self.assertEqual(len(notes), 1)
        text = notes[0][1]
        for part in ('SHORT DOGE-USDT', 'OI_PRICE_EXPANSION_PROXY_SHORT_1H', 'Риск $1.60 (2% от $80)', 'маржа 5×', '10×',
                     'не проверен'):
            self.assertIn(part, text)

    def test_message_is_concise(self):
        (notes, rep), st = self.run_prepare([row()])
        self.assertLessEqual(len(notes[0][1].splitlines()), 8)

    def test_no_duplicate_while_same_symbol_model_open(self):
        first = row(rid='DOGE:first')
        state = {'notified': {}}
        (notes, _), state = self.run_prepare([first], state=state)
        self.assertEqual(len(notes), 1)
        # первая сделка ещё открыта в журнале, пришёл новый сигнал той же пары
        opened = dict(first, status='open')
        second = row(rid='DOGE:second')
        (notes, rep), state = self.run_prepare([opened, second], state=state)
        self.assertEqual(notes, [])
        self.assertEqual(rep['skips_this_run'][0]['reason'], 'DUPLICATE_OPEN_TRADE_SAME_SYMBOL_MODEL')
        # после закрытия — можно снова
        closed = dict(first, status='closed')
        third = row(rid='DOGE:third')
        (notes, rep), state = self.run_prepare([closed, third], state=state)
        self.assertEqual(len(notes), 1)
        # другая монета той же модели не блокируется
        other = row(rid='SOL:one', symbol='SOL')
        (notes, rep), state = self.run_prepare([opened, other], state=state)
        self.assertEqual(len(notes), 1)

    def test_other_models_are_not_sent(self):
        (notes, rep), st = self.run_prepare([row(strategy='BREAK_RETEST_SHORT_1H')])
        self.assertEqual(notes, [])

    def test_btc_transition_and_unknown_skipped_with_reason(self):
        for regime in ('TRANSITION', 'UNKNOWN'):
            (notes, rep), st = self.run_prepare([row(rid='a' + regime)], regime=regime)
            self.assertEqual(notes, [])
            self.assertEqual(rep['skips_this_run'][0]['reason'], 'BTC_4H_' + regime + '_SHORT')

    def test_btc_downtrend_and_range_allowed(self):
        for regime in ('DOWNTREND', 'RANGE'):
            (notes, rep), st = self.run_prepare([row(rid='b' + regime)], regime=regime)
            self.assertEqual(len(notes), 1)

    def test_long_model_regime_rules(self):
        lm = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'
        for regime, ok in (('UPTREND', True), ('RANGE', True), ('DOWNTREND', False), ('TRANSITION', False), ('UNKNOWN', False)):
            r = row(strategy=lm, ref=100.0, stop=97.0, take=106.0, side='LONG', rid='L' + regime)
            (notes, rep), st = self.run_prepare([r], regime=regime)
            self.assertEqual(len(notes), 1 if ok else 0, regime)
            if ok:
                self.assertIn('LONG DOGE-USDT', notes[0][1])
                self.assertIn('🔺', notes[0][1])
            else:
                self.assertEqual(rep['skips_this_run'][0]['reason'], f'BTC_4H_{regime}_LONG')

    def test_long_model_min_stop(self):
        lm = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'
        r = row(strategy=lm, ref=100.0, stop=99.0, take=102.0, side='LONG', rid='Lstop')
        (notes, rep), st = self.run_prepare([r], regime='UPTREND')
        self.assertEqual(notes, [])

    def test_min_stop_filter(self):
        (notes, rep), st = self.run_prepare([row(stop=101.5)])      # 1.5% < 2%
        self.assertEqual(notes, [])
        self.assertTrue(rep['skips_this_run'][0]['reason'].startswith('STOP_1.50PCT_BELOW_2PCT'))
        (notes, rep), st = self.run_prepare([row(stop=102.0, rid='x2')])   # ровно 2% проходит
        self.assertEqual(len(notes), 1)

    def test_no_duplicate_after_sent(self):
        (notes, rep), st = self.run_prepare([row()])
        (notes2, rep2), st = self.run_prepare([row()], state=st)
        self.assertEqual(notes2, [])

    def test_max_signals_per_day(self):
        rows = [row(rid=f'r{i}', symbol=f'C{i}') for i in range(5)]
        (notes, rep), st = self.run_prepare(rows, settings=dict(S, max_signals_per_day=3))
        self.assertEqual(len(notes), 3)
        self.assertTrue(any(s['reason'].startswith('MAX_SIGNALS_PER_DAY') for s in rep['skips_this_run']))

    def test_daily_loss_guard_halts_and_notifies_once(self):
        day0 = NOW // ps.DAY_MS * ps.DAY_MS
        closed = [{'id': f'old{i}', 'status': 'closed', 'net_r': -1.05, 'exit_ms': day0 + H, 'strategy': 'x'}
                  for i in range(3)]               # -3.15R * 2% = -6.3% <= -6%
        state = {'notified': {}, 'public_signals': {'sent': {f'old{i}': {'ts': day0 + 1} for i in range(3)},
                                                    'skip_log': [], 'seen_skips': {}}}
        (notes, rep), st = self.run_prepare([row(rid='new1')], state=state, paper_extra=closed,
                                            settings=dict(S, max_signals_per_day=10))
        self.assertTrue(rep['halted'])
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')], [])
        halt = [k for k, _ in notes if k.startswith('PUBLIC_HALT:')]
        self.assertEqual(len(halt), 1)
        st['notified'][halt[0]] = NOW       # как будто отправлено
        (notes2, rep2), st = self.run_prepare([row(rid='new2', symbol='XYZ')], state=st, paper_extra=closed,
                                              settings=dict(S, max_signals_per_day=10))
        self.assertEqual(notes2, [])       # повторное уведомление не приходит

    def test_loss_from_yesterday_does_not_halt(self):
        day0 = NOW // ps.DAY_MS * ps.DAY_MS
        closed = [{'id': f'old{i}', 'status': 'closed', 'net_r': -1.1, 'exit_ms': day0 - H, 'strategy': 'x'}
                  for i in range(4)]
        state = {'notified': {}, 'public_signals': {'sent': {f'old{i}': {'ts': day0 - 2 * H} for i in range(4)},
                                                    'skip_log': [], 'seen_skips': {}}}
        (notes, rep), st = self.run_prepare([row(rid='new1')], state=state, paper_extra=closed)
        self.assertFalse(rep['halted'])
        self.assertEqual(len(notes), 1)

    def test_real_regime_function_with_downtrend_series(self):
        mk = downtrend_market()
        close_ms = mk[('BTC', '4h')][-1]['t'] + H4
        self.assertEqual(ps.btc_regime(mk, close_ms), 'DOWNTREND')
        self.assertEqual(ps.btc_regime({}, close_ms), 'UNKNOWN')

    def test_settings_env_override(self):
        with mock.patch.dict('os.environ', {'DEPOSIT_USD': '200', 'RISK_PCT': '1', 'ACTIVE_MODELS': 'A,B'}):
            s = ps.load_settings('/nonexistent')
        self.assertEqual((s['deposit_usd'], s['risk_pct'], s['active_models']), (200.0, 1.0, ['A', 'B']))


if __name__ == '__main__':
    unittest.main()
