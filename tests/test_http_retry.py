import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import http_retry as hr

LIMIT = {'code': 100410, 'msg': 'try later'}
OK = {'code': 0, 'data': []}


class RetryTests(unittest.TestCase):
    def run_seq(self, seq, stats=None, rand=lambda: 0.0):
        calls, sleeps = [], []
        it = iter(seq)

        def call():
            calls.append(1)
            return next(it)
        doc = hr.call_with_retry(call, sleep=sleeps.append, rand=rand, stats=stats or hr.Stats())
        return doc, len(calls), sleeps

    def test_no_retry_on_success(self):
        doc, n, sl = self.run_seq([OK])
        self.assertEqual((doc, n, sl), (OK, 1, []))

    def test_recovers_after_limit_with_backoff_1_2_4(self):
        st = hr.Stats()
        doc, n, sl = self.run_seq([LIMIT, LIMIT, LIMIT, OK], st)
        self.assertEqual(doc, OK)
        self.assertEqual(n, 4)
        self.assertEqual(sl, [1.0, 2.0, 4.0])
        self.assertEqual((st.retries, st.recovered, st.exhausted), (3, 1, 0))

    def test_gives_up_after_three_retries_and_returns_last_doc(self):
        st = hr.Stats()
        doc, n, sl = self.run_seq([LIMIT] * 10, st)
        self.assertEqual(doc, LIMIT)
        self.assertEqual(n, 4)                                   # 1 + 3 повтора
        self.assertEqual(len(sl), 3)
        self.assertEqual(st.exhausted, 1)

    def test_jitter_up_to_30_percent(self):
        doc, n, sl = self.run_seq([LIMIT, LIMIT, LIMIT, OK], rand=lambda: 1.0)
        self.assertEqual([round(x, 3) for x in sl], [1.3, 2.6, 5.2])

    def test_other_codes_are_not_retried(self):
        for d in ({'code': 100001, 'msg': 'sign'}, {'code': 0}, [1, 2], None):
            doc, n, sl = self.run_seq([d])
            self.assertEqual((n, sl), (1, []))

    def test_total_sleep_budget_bounds_run_time(self):
        st = hr.Stats(max_total_sleep_s=2.5)
        doc, n, sl = self.run_seq([LIMIT] * 10, st)
        self.assertEqual(doc, LIMIT)
        self.assertLessEqual(sum(sl), 2.5)
        self.assertEqual(sl, [1.0])                              # 1 + 2 > 2.5 — следующий повтор не делается
        self.assertEqual(st.exhausted, 1)
        # бюджет общий: при исчерпании повторов уже нет
        doc2, n2, sl2 = self.run_seq([LIMIT] * 10, st)
        self.assertEqual(n2, 2 if sum(sl) + 1 <= 2.5 else 1)
        self.assertLessEqual(st.slept, 2.5)

    def test_total_worst_case_is_bounded(self):
        self.assertEqual(sum(hr.DELAYS) * (1 + hr.JITTER), 7 * 1.3)
        self.assertLessEqual(hr.MAX_TOTAL_SLEEP_S, 180)


class ScannerWiringTests(unittest.TestCase):
    def test_http_json_retries_bingx_get_only(self):
        import scanner
        seq = [LIMIT, OK]
        with mock.patch.object(scanner, '_http_json_once', side_effect=lambda *a, **k: seq.pop(0)) as m, \
                mock.patch.object(hr.time, 'sleep') as sl:
            doc = scanner.http_json('https://open-api.bingx.com/openApi/swap/v3/quote/klines', {'symbol': 'A-USDT'})
        self.assertEqual(doc, OK)
        self.assertEqual(m.call_count, 2)
        self.assertEqual(sl.call_count, 1)
        # другие хосты и POST не повторяются
        with mock.patch.object(scanner, '_http_json_once', return_value=LIMIT) as m, mock.patch.object(hr.time, 'sleep') as sl:
            scanner.http_json('https://api.bitget.com/x')
            scanner.http_json('https://open-api.bingx.com/x', post={'a': 1})
        self.assertEqual(m.call_count, 2)
        self.assertEqual(sl.call_count, 0)

    def test_fetch_bingx_uses_http_json_retry(self):
        import scanner
        row = [1_700_000_000_000, 1, 2, 0.5, 1.5, 10]
        seq = [LIMIT, {'code': 0, 'data': [row]}]
        with mock.patch.object(scanner, '_http_json_once', side_effect=lambda *a, **k: seq.pop(0)), \
                mock.patch.object(hr.time, 'sleep'), mock.patch.object(scanner.KLINE_PACER, 'wait'):
            bars = scanner.fetch_bingx('AAA', '15m')
        self.assertEqual(len(bars), 1)

    def test_pump_fade_and_vwap_get_retrying_fetch(self):
        import scanner, inspect
        src = inspect.getsource(scanner)
        self.assertIn('pump_fade.scan(state,int(time.time()*1000),_pub_settings[\'pump_fade\'],http_json)', src)
        self.assertIn('vwap_range.scan(state,int(time.time()*1000),_pub_settings[\'vwap_range\'],http_json)', src)


if __name__ == '__main__':
    unittest.main()
