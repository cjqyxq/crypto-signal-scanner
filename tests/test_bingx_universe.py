"""Crypto-only BingX universe selection, with honest raw coverage accounting."""
import unittest
from bingx_universe import extract_symbols, select, active_symbols, rank_crash_tickers


class BingXUniverseTests(unittest.TestCase):
    def test_ncco_commodity_derivatives_are_excluded_from_crypto_rotation(self):
        payload = {'code': 0, 'data': [
            {'symbol': 'BTC-USDT', 'status': 'online'},
            {'symbol': 'ETH-USDT', 'status': 'online'},
            {'symbol': 'NCCOALUMINIUM2USD-USDT', 'status': 'online'},
            {'symbol': 'NCCOHEATINGOIL2USD-USDT', 'status': 'online'},
            {'symbol': 'NCFXEUR2USD-USDT', 'status': 'online'},
            {'symbol': 'NCSKKOD2USD-USDT', 'status': 'online'},
            {'symbol': 'PAUSED-USDT', 'status': 'pause'},
        ]}
        self.assertEqual(extract_symbols(payload), ['BTC', 'ETH'])
        self.assertEqual(len(extract_symbols(payload, include_non_crypto=True)), 6)
        state = {}
        symbols, info = select(payload, state, core=('BTC',), rotating=3)
        self.assertEqual(symbols, ['BTC', 'ETH'])
        self.assertEqual(info['total_listed_usdt'], 6)
        self.assertEqual(info['eligible_crypto_usdt'], 2)
        self.assertEqual(info['excluded_non_crypto'], 4)
        self.assertEqual(info['unscanned_this_cycle'], 0)

    def test_active_paper_crypto_positions_remain_pinned(self):
        payload = {'code': 0, 'data': [
            {'symbol': x + '-USDT'} for x in
            ['BTC', 'ETH', 'SOL', 'TRX', 'NCCOALUMINIUM2USD']
        ]}
        journal = {'trades': [
            {'symbol': 'SOL', 'status': 'open'},
            {'symbol': 'TRX', 'status': 'pending'},
            {'symbol': 'ETH', 'status': 'closed'},
        ]}
        pinned = active_symbols(journal)
        self.assertEqual(pinned, ['SOL', 'TRX'])
        symbols, info = select(payload, {}, core=('BTC',), rotating=1, pinned=pinned)
        self.assertEqual(symbols, ['BTC', 'SOL', 'TRX'])
        self.assertEqual(info['active_paper_pinned_count'], 2)
        self.assertTrue(info['priority_exceeds_normal_budget'])
        self.assertNotIn('NCCOALUMINIUM2USD', symbols)

    def test_24h_crash_prefilter_keeps_paper_and_rotation(self):
        universe = ['BTC', 'ETH', 'DOT'] + ['ALT' + str(i) for i in range(15)]
        payload = {'code': 0, 'data': [
            {'symbol': x + '-USDT', 'status': 'online'} for x in universe
        ]}
        def row(drop, volume=1_000_000, spread=5):
            return {'price_change_24h_pct': -drop,
                    'quote_volume_24h_usdt': volume, 'spread_bps': spread}
        tickers = {'ALT' + str(i): row(30-i) for i in range(15)}
        tickers['ALT0'] = row(50, volume=1000)  # Unsafe turnover
        tickers['ALT1'] = row(48, spread=90)     # Unsafe spread
        tickers['ALT2'] = row(45)               # Highest qualified
        state = {}
        selected, info = select(payload, state, core=('BTC', 'ETH'),
                                rotating=10, pinned=('DOT',),
                                tickers=tickers, spotlight_limit=4,
                                min_rotation=3)
        self.assertIn('BTC', selected)
        self.assertIn('ETH', selected)
        self.assertIn('DOT', selected)
        self.assertEqual(len(selected), len(set(selected)))
        self.assertEqual(info['selected_for_scan'], 12)
        self.assertEqual(info['ticker_spotlight_count'], 4)
        self.assertGreaterEqual(info['rotating_count'], 3)
        self.assertEqual(info['ticker_spotlight_symbols'][0], 'ALT2')
        self.assertNotIn('ALT0', info['ticker_spotlight_symbols'])
        self.assertNotIn('ALT1', info['ticker_spotlight_symbols'])
        self.assertFalse(info['full_universe_scanned_this_cycle'])
        self.assertEqual(info['ticker_24h_crash_watch_top'][0]['status'],
                         'TICKER_WATCH_ONLY_NOT_SHORT')
        self.assertEqual(info['ticker_24h_screened_count'], 15)

    def test_missing_or_invalid_24h_percent_never_promotes_ticker(self):
        tickers = {
            'A': {'price_change_24h_pct': None, 'quote_volume_24h_usdt': 1e6,
                  'spread_bps': 1},
            'B': {'price_change_24h_pct': float('nan'), 'quote_volume_24h_usdt': 1e6,
                  'spread_bps': 1},
            'C': {'price_change_24h_pct': -30, 'quote_volume_24h_usdt': 1e4,
                  'spread_bps': 1},
            'D': {'price_change_24h_pct': -10, 'quote_volume_24h_usdt': 1e6,
                  'spread_bps': 3},
            'E': {'price_change_24h_pct': -25, 'quote_volume_24h_usdt': 1e6,
                  'spread_bps': 70},
        }
        self.assertEqual(rank_crash_tickers(tickers, list(tickers)), ['D'])

    def test_priority_over_budget_is_preserved_without_ticker_bypass(self):
        symbols = ['BTC', 'ETH', 'DOT', 'SOL', 'X']
        payload = {'code': 0, 'data': [{'symbol': x + '-USDT'} for x in symbols]}
        tickers = {'X': {'price_change_24h_pct': -50,
                         'quote_volume_24h_usdt': 1e6, 'spread_bps': 1}}
        selected, info = select(payload, {}, core=('BTC',), rotating=1,
                                pinned=('ETH', 'DOT', 'SOL'), tickers=tickers)
        self.assertEqual(selected, ['BTC', 'DOT', 'ETH', 'SOL'])
        self.assertEqual(info['ticker_spotlight_count'], 0)
        self.assertTrue(info['priority_exceeds_normal_budget'])


if __name__ == '__main__':
    unittest.main()
