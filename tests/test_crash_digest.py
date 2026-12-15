"""WATCH digest: send only once, gate on native BingX ticker liquidity."""
import unittest
from crash_digest import (parse_tickers,prepare,delivered,
                          MIN_QUOTE_VOLUME_USDT,DIGEST_INTERVAL_MS)
HOUR=3600000
NOW=1800000000000

def ticker(symbol='BTC',q=1_000_000,bid=99.9,ask=100.1,t=NOW):
    return {'symbol':symbol+'-USDT','quoteVolume':str(q),
            'bidPrice':str(bid),'askPrice':str(ask),'closeTime':t}

def event(close=NOW,level=20):
    return {'threshold_crossed_pct':level,'windows':[{'hours':24,'threshold_pct':level}],
            'volume_ratio':1.6,'close':100.0,'bar_close_ms':close}

class CrashDigestTests(unittest.TestCase):
    def test_ticker_requires_credible_bingx_data(self):
        result=parse_tickers({'code':0,'data':[ticker('BTC'),
                       ticker('ETH',q=100),ticker('OLD',t=NOW-700_000),
                       ticker('BAD',bid=101,ask=100)]},NOW)
        self.assertEqual(set(result),{'BTC','ETH'})
        self.assertEqual(result['BTC']['quote_volume_24h_usdt'],1_000_000)
        with self.assertRaises(ValueError):
            parse_tickers({'code':100410,'data':[ticker()]},NOW)
        with self.assertRaises(ValueError):
            parse_tickers({'code':0,'data':[ticker('OLD',t=NOW-700_000)]},NOW)

    def test_filter_weak_and_wide_then_batch(self):
        market={'BTC':[('1h',event())],
                'ETH':[('4h',event(level=10))],
                'SHIT':[('1h',event(level=40))],
                'WIDE':[('4h',event(level=30))]}
        data=parse_tickers({'code':0,'data':[
            ticker('BTC'),ticker('ETH',q=2_000_000),
            ticker('SHIT',q=1000),ticker('WIDE',bid=95,ask=105)]},NOW)
        state={'notified':{}}
        message,stats=prepare(market,state,NOW,data)
        self.assertIsNotNone(message)
        self.assertTrue(message[0].startswith('WATCH_DIGEST:'))
        self.assertIn('BTC',message[1])
        self.assertIn('ETH',message[1])
        self.assertNotIn('SHIT',message[1])
        self.assertNotIn('WIDE',message[1])
        self.assertEqual(stats['gate']['low_turnover'],1)
        self.assertEqual(stats['gate']['wide_spread'],1)
        self.assertEqual(stats['digest_included'],2)
        self.assertEqual(stats['telegram_watch_messages_planned'],1)
        self.assertEqual(len(state['crash_digest_pending']),2)

    def test_telegram_failure_does_not_mark_delivered(self):
        data=parse_tickers({'code':0,'data':[ticker()]},NOW)
        market={'BTC':[('1h',event())]}
        state={}
        msg,stats=prepare(market,state,NOW,data)
        # Deliberately do NOT invoke delivered (simulating failed send).
        self.assertNotIn('crash_alerts',state)
        msg2,stats2=prepare({},state,NOW+30_000,data)
        self.assertIsNotNone(msg2)
        self.assertEqual(stats2['pending'],1)
        delivered(state,NOW+30_000)
        self.assertEqual(state['crash_digest_pending'],{})
        self.assertEqual(state['crash_alerts']['BTC']['level'],20)

    def test_queue_unsent_events_while_hourly_cooldown_active(self):
        data=parse_tickers({'code':0,'data':[ticker('BTC'),ticker('ETH')]},NOW)
        state={}
        market={'BTC':[('1h',event())]}
        digest,stat=prepare(market,state,NOW,data)
        self.assertIsNotNone(digest)
        delivered(state,NOW)
        # Other coin crosses after 15 minutes: held, NOT dropped.
        market={'ETH':[('1h',event(NOW+15*60*1000,level=15))]}
        msg,stats=prepare(market,state,NOW+15*60*1000,data)
        self.assertIsNone(msg)
        self.assertEqual(stats['status'],'PENDING_HOURLY_DIGEST')
        self.assertIn('ETH',state['crash_digest_pending'])
        msg,stats=prepare({},state,NOW+DIGEST_INTERVAL_MS+1000,data)
        self.assertIn('ETH',msg[1])
        self.assertEqual(stats['telegram_watch_messages_planned'],1)
        delivered(state,NOW+DIGEST_INTERVAL_MS+1000)
        self.assertEqual(state['crash_alerts']['ETH']['level'],15)
        # Same event inside the 6h per-coin cooldown must not alert again.
        msg,stats=prepare(market,state,NOW+DIGEST_INTERVAL_MS+15_000,data)
        self.assertIsNone(msg)

    def test_stronger_escalation_realerts_after_digest_window(self):
        data=parse_tickers({'code':0,'data':[ticker()]},NOW)
        state={}
        prepare({'BTC':[('1h',event(level=10))]},state,NOW,data)
        delivered(state,NOW)
        later=NOW+DIGEST_INTERVAL_MS+10
        msg,stat=prepare({'BTC':[('1h',event(later,level=20))]},state,later,data)
        self.assertIn('BTC',msg[1])
        self.assertEqual(stat['digest_included'],1)

    def test_24h_ticker_change_is_optional_percent_not_ratio(self):
        good = dict(ticker('DROP'), priceChangePercent='-12.5')
        missing = ticker('MISSING')
        malformed = dict(ticker('BAD_PERCENT'), priceChangePercent='not-a-number')
        extreme = dict(ticker('EXTREME'), priceChangePercent='-125')
        data = parse_tickers({'code': 0, 'data': [
            good, missing, malformed, extreme
        ]}, NOW)
        self.assertEqual(data['DROP']['price_change_24h_pct'], -12.5)
        self.assertIsNone(data['MISSING']['price_change_24h_pct'])
        self.assertIsNone(data['BAD_PERCENT']['price_change_24h_pct'])
        self.assertIsNone(data['EXTREME']['price_change_24h_pct'])
        self.assertEqual(len(data), 4)

    def test_no_ticker_never_sends_watch(self):
        state={}
        digest,stat=prepare({'BTC':[('1h',event())]},state,NOW,{})
        self.assertIsNone(digest)
        self.assertEqual(stat['gate']['no_ticker'],1)
        self.assertEqual(stat['telegram_watch_messages_planned'],0)

    def test_not_a_trade_signal(self):
        data=parse_tickers({'code':0,'data':[ticker()]},NOW)
        text,_=prepare({'BTC':[('1h',event())]}, {}, NOW,data)
        self.assertIn('不构成做多或做空信号',text[1])
        self.assertIn('WATCH',text[1])
