"""Алерт «Кандидат на повышение» для paper-моделей: критерии, дедупликация, повтор только после выпадения."""
import unittest
from unittest import mock

import promotion_alert as pa
import public_signals as ps
import test_public_signals as tp

DAY = 86_400_000
NOW = tp.NOW
M = 'RS_LONG_VS_BTC_DOWN_1H'   # paper-only модель (VWAP_RANGE_REV_1H переведена в live 14.12.2026)
S = dict(tp.S)


def paper(rs_by_day, model=M, start=None):
    """rs_by_day: {день (0..): [R, ...]} -> книга paper."""
    start = start if start is not None else NOW - 30 * DAY
    book, k = {}, 0
    for d, rs in rs_by_day.items():
        for r in rs:
            k += 1
            book[f'{model}:{k}'] = {'ts': start, 'strategy': model, 'symbol': 'X', 'status': 'closed', 'r': r,
                                    'closed_ms': start + d * DAY + 3_600_000 * (k % 5)}
    return book


def good(n_days=5, per_day=5):
    # чередование +1.5 / −0.5 даёт PF 3, распределено по дням
    return {d: [1.5 if i % 2 == 0 else -0.5 for i in range(per_day)] for d in range(n_days)}


class CriteriaTests(unittest.TestCase):
    def cfg(self, **kw):
        return dict(pa.DEFAULT, **kw)

    def stats(self, book):
        return pa.model_stats({'paper': book})[M]

    def test_qualifies(self):
        st = self.stats(paper(good(5, 5)))                       # 25 сделок
        self.assertTrue(pa.qualifies(st, self.cfg()))
        self.assertEqual(st['n'], 25)
        self.assertGreater(st['r_without_best_day'], 0)

    def test_too_few_trades(self):
        st = self.stats(paper(good(3, 5)))                       # 15 < 20
        self.assertEqual(st['n'], 15)
        self.assertGreater(st['pf'], 1.3)
        self.assertFalse(pa.qualifies(st, self.cfg()))
        self.assertTrue(pa.qualifies(st, self.cfg(min_trades=15)))

    def test_one_day_driven_is_rejected(self):
        # один очень прибыльный день и остальные дни в минусе: общий R > 0 и PF > 1.3, но без лучшего дня R < 0
        book = paper({0: [6.0] * 5, 1: [-0.5] * 5, 2: [-0.5] * 5, 3: [-0.5] * 4 + [1.0], 4: [-0.5] * 5})
        st = self.stats(book)
        self.assertGreaterEqual(st['n'], 20)
        self.assertGreater(st['total_r'], 0)
        self.assertGreater(st['pf'], 1.3)
        self.assertLess(st['r_without_best_day'], 0)
        self.assertFalse(pa.qualifies(st, self.cfg()))

    def test_pf_and_total_thresholds(self):
        low = paper({d: [1.0 if i % 3 == 0 else -1.0 for i in range(6)] for d in range(5)})   # PF 0.5
        self.assertLess(self.stats(low)['pf'], 1.3)
        self.assertFalse(pa.qualifies(self.stats(low), self.cfg()))
        self.assertFalse(pa.qualifies(self.stats(paper(good())), self.cfg(min_pf=5.0)))

    def test_days_are_utc_calendar_days_by_close_time(self):
        st = self.stats(paper(good(5, 5)))
        self.assertEqual(len({st['best_day']}), 1)
        self.assertRegex(st['best_day'], r'^\d{4}-\d{2}-\d{2}$')

    def test_open_trades_and_live_models_ignored(self):
        book = paper(good())
        book['open1'] = {'ts': NOW, 'strategy': M, 'status': 'open', 'r': None}
        st = pa.model_stats({'paper': book})[M]
        self.assertEqual(st['n'], 25)
        self.assertEqual(pa.model_stats({'paper': book}, None, [M]), {})
        self.assertEqual(pa.model_stats({'paper': book}, {'OTHER'}), {})

    def test_text_is_russian_and_says_not_a_signal(self):
        t = pa.text(M, self.stats(paper(good())))
        for part in ('📈 Кандидат на повышение: ' + M, '25 сделок', 'винрейт', 'PF', 'без лучшего дня', 'НЕ торговый сигнал',
                     'только по твоему решению', 'автоматически ничего не меняется'):
            self.assertIn(part, t)


class DedupeTests(unittest.TestCase):
    def test_once_then_no_repeat_then_requalify(self):
        psd = {'paper': paper(good())}
        n1 = pa.evaluate(psd, S, NOW)
        self.assertEqual(len(n1), 1)
        self.assertIn('PUBLIC_PROMO_CANDIDATE:' + M + ':1', n1[0][0])
        self.assertEqual(pa.evaluate(psd, S, NOW + 3_600_000), [])                 # уже уведомляли
        self.assertTrue(psd['promotion_alerted'][M]['active'])
        # выпала: добавили серию убытков
        for i in range(30):
            psd['paper'][f'loss{i}'] = {'ts': NOW, 'strategy': M, 'status': 'closed', 'r': -1.0, 'closed_ms': NOW - 2 * DAY}
        self.assertEqual(pa.evaluate(psd, S, NOW + 7_200_000), [])
        self.assertFalse(psd['promotion_alerted'][M]['active'])
        # снова соответствует
        for i in range(60):
            psd['paper'][f'win{i}'] = {'ts': NOW, 'strategy': M, 'status': 'closed', 'r': 2.0,
                                       'closed_ms': NOW - (3 + i % 4) * DAY}
        n2 = pa.evaluate(psd, S, NOW + 9_000_000)
        self.assertEqual(len(n2), 1)
        self.assertIn(':2', n2[0][0])

    def test_disabled(self):
        psd = {'paper': paper(good())}
        self.assertEqual(pa.evaluate(psd, dict(S, promotion_alert=dict(pa.DEFAULT, enabled=False)), NOW), [])

    def test_marker_has_no_trade_details(self):
        psd = {'paper': paper(good())}
        pa.evaluate(psd, S, NOW)
        self.assertEqual(set(psd['promotion_alerted'][M]), {'active', 'alerts', 'day'})

    def test_prepare_sends_alert_without_using_daily_signal_cap(self):
        state = {'notified': {}, 'public_signals': {'sent': {}, 'virtual': {}, 'paper': paper(good()), 'skip_log': [],
                                                    'seen_skips': {}}}
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'):
            notes, rep = ps.prepare('/tmp', {'trades': []}, {'trades': []}, state, {}, NOW, None, S)
        promo = [(k, t) for k, t in notes if k.startswith('PUBLIC_PROMO_CANDIDATE:')]
        self.assertEqual(len(promo), 1)
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL:')], [])
        self.assertEqual(rep.get('signals_sent_today_utc', 0), 0)
        # повторный запуск — без повтора
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'):
            notes, rep = ps.prepare('/tmp', {'trades': []}, {'trades': []}, state, {}, NOW + 900_000, None, S)
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_PROMO_CANDIDATE:')], [])


if __name__ == '__main__':
    unittest.main()
