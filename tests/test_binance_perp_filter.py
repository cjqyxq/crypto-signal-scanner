"""Tests for binance_perp_filter：Binance USDT-M 永续可下单性白名单。"""
import unittest

import binance_perp_filter as bf

EXCHANGE_INFO_SUCCESS = {
    'code': '0',
    'symbols': [
        {'symbol': 'BTCUSDT', 'baseAsset': 'BTC', 'quoteAsset': 'USDT',
         'contractType': 'PERPETUAL', 'status': 'TRADING'},
        {'symbol': 'ETHUSDT', 'baseAsset': 'ETH', 'quoteAsset': 'USDT',
         'contractType': 'PERPETUAL', 'status': 'TRADING'},
        {'symbol': '1000SHIBUSDT', 'baseAsset': '1000SHIB', 'quoteAsset': 'USDT',
         'contractType': 'PERPETUAL', 'status': 'TRADING'},
        {'symbol': 'SHIBUSDT', 'baseAsset': 'SHIB', 'quoteAsset': 'USDT',
         'contractType': 'PERPETUAL', 'status': 'TRADING'},
        {'symbol': 'BTCDOMUSDT', 'baseAsset': 'BTCDOM', 'quoteAsset': 'USDT',
         'contractType': 'PERPETUAL', 'status': 'TRADING'},
        # 非永续：必须排除
        {'symbol': 'BTCUSD_PERP', 'baseAsset': 'BTC', 'quoteAsset': 'USD',
         'contractType': 'FUTURES', 'status': 'TRADING'},
        # 非 USDT 计价：必须排除
        {'symbol': 'BTCEUR', 'baseAsset': 'BTC', 'quoteAsset': 'EUR',
         'contractType': 'PERPETUAL', 'status': 'TRADING'},
        # 停牌合约：必须排除
        {'symbol': 'SOLUSDT', 'baseAsset': 'SOL', 'quoteAsset': 'USDT',
         'contractType': 'PERPETUAL', 'status': 'BREAK'},
    ],
}


class BasesParseTests(unittest.TestCase):
    def test_parses_perpetual_usdt(self):
        bases = bf.bases(EXCHANGE_INFO_SUCCESS)
        self.assertEqual(bases, {'BTC', 'ETH', 'SHIB', '1000SHIB', 'BTCDOM'})

    def test_empty_symbols_raises(self):
        with self.assertRaises(ValueError):
            bf.bases({'symbols': None})
        with self.assertRaises(ValueError):
            bf.bases({'symbols': 'not-a-list'})

    def test_bad_payload_raises(self):
        with self.assertRaises(ValueError):
            bf.bases({'code': '400'})
        with self.assertRaises(ValueError):
            bf.bases({})


class ListedMappingTests(unittest.TestCase):
    def setUp(self):
        self.bases = {'BTC', 'ETH', '1000SHIB', 'BTCDOM'}

    def test_direct_match(self):
        self.assertTrue(bf.listed_on_binance('BTC', self.bases))

    def test_case_insensitive(self):
        self.assertTrue(bf.listed_on_binance('btc', self.bases))

    def test_1000_variant_mapping(self):
        self.assertTrue(bf.listed_on_binance('SHIB', self.bases))

    def test_not_listed(self):
        self.assertFalse(bf.listed_on_binance('SOL', self.bases))

    def test_empty_input(self):
        self.assertFalse(bf.listed_on_binance('', self.bases))
        self.assertFalse(bf.listed_on_binance(None, self.bases))


class FilterSymbolsTests(unittest.TestCase):
    def setUp(self):
        self.bases = {'BTC', 'ETH', '1000SHIB'}

    def test_keeps_listed_and_pinned(self):
        kept, excluded = bf.filter_symbols(
            ['BTC', 'ETH', 'SOL', 'PEPE', 'AAVE'], self.bases,
            pinned={'SOL'})
        self.assertEqual(kept, ['BTC', 'ETH', 'SOL'])
        self.assertEqual(excluded, ['PEPE', 'AAVE'])

    def test_empty_whitelist_fail_open(self):
        kept, excluded = bf.filter_symbols(['BTC', 'SOL'], set())
        self.assertEqual(kept, ['BTC', 'SOL'])
        self.assertEqual(excluded, [])

    def test_none_whitelist_fail_open(self):
        kept, excluded = bf.filter_symbols(['BTC', 'SOL'], None)
        self.assertEqual(kept, ['BTC', 'SOL'])
        self.assertEqual(excluded, [])


class CacheWhitelistTests(unittest.TestCase):
    def test_success_refreshes_cache(self):
        state = {}
        now_ms = 1_700_000_000_000

        def fetch(url):
            self.assertEqual(url, bf.EXCHANGE_INFO_URL)
            return EXCHANGE_INFO_SUCCESS

        bases, info = bf.cache_whitelist(state, now_ms, fetch, force=True)
        self.assertEqual(bases, {'BTC', 'ETH', 'SHIB', '1000SHIB', 'BTCDOM'})
        self.assertFalse(info['cached'])
        self.assertEqual(info['error'], None)
        self.assertTrue(info['count'] > 0)

    def test_cache_not_refreshed_when_fresh(self):
        state = {'binance_perp': {'bases': ['BTC'], 'fetched_ms': 1_700_000_000_000}}
        fetched = []

        def fetch(url):
            fetched.append(url)
            raise AssertionError('fetch should not be called')

        bases, info = bf.cache_whitelist(state, 1_700_000_000_000, fetch)
        self.assertEqual(bases, {'BTC'})
        self.assertTrue(info['cached'])
        self.assertEqual(fetched, [])

    def test_fetch_failure_keeps_stale_cache(self):
        state = {'binance_perp': {'bases': ['ETH'], 'fetched_ms': 1_700_000_000_000}}
        now_ms = 1_700_000_086_400_000  # 1 day later (stale)

        def fetch(url):
            raise RuntimeError('network down')

        bases, info = bf.cache_whitelist(state, now_ms, fetch)
        self.assertEqual(bases, {'ETH'})
        self.assertFalse(info['cached'])
        self.assertEqual(info['error'], 'RuntimeError')

    def test_never_fetched_returns_none(self):
        state = {}
        bases, info = bf.cache_whitelist(state, 1_700_000_000_000,
                                       lambda url: (_ for _ in ()).throw(RuntimeError('x')))
        self.assertIsNone(bases)
        self.assertEqual(info['error'], 'RuntimeError')

    def test_repo_snapshot_fallback(self):
        import json
        import os
        import tempfile
        state = {}
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, 'whitelist.json')
            with open(path, 'w', encoding='utf-8') as fh:
                json.dump({'fetched_utc': '2026-12-15T00:00:00Z', 'bases': ['BTC', '1000SHIB']}, fh)
            bases, info = bf.cache_whitelist(
                state, 1_700_000_000_000,
                lambda url: (_ for _ in ()).throw(RuntimeError('451')),
                fallback_path=path)
        self.assertEqual(bases, {'BTC', '1000SHIB'})
        self.assertEqual(info['source'], 'repo_snapshot')
        self.assertEqual(info['error'], 'RuntimeError')

    def test_repo_snapshot_missing_fail_open(self):
        state = {}
        bases, info = bf.cache_whitelist(
            state, 1_700_000_000_000,
            lambda url: (_ for _ in ()).throw(RuntimeError('451')),
            fallback_path='C:/nonexistent/whitelist.json')
        self.assertIsNone(bases)

    def test_refresh_snapshot_writes_file(self):
        import json
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, 'wl.json')
            doc = bf.refresh_snapshot(path, fetch=lambda url: EXCHANGE_INFO_SUCCESS,
                                      now_ms=1_700_000_000_000)
            self.assertEqual(doc['count'], 5)
            saved = json.loads(open(path, encoding='utf-8').read())
            self.assertIn('BTC', saved['bases'])
            self.assertEqual(saved['fetched_utc'], '2023-11-14T22:13:20Z')


if __name__ == '__main__':
    unittest.main()
