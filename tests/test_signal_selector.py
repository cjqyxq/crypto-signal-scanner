"""No-lookahead signal screening; only observation-time, NEVER live-ready."""
import unittest
from signal_selector import screen
from paper_journal import HOLDS

H=3600000
F=4*H
BASE=1800000000000
BASE-=BASE%F

def candle(t,close=100.,volume=100.):
    return {'t':t,'o':close-.2,'h':close+1.,'l':close-1.,
            'c':close,'v':volume}

def candidate(t):
    return {'symbol':'ETH','strategy':'EMA_PULLBACK_LONG_1H','side':'LONG',
            'frame':'1h','source':'BingX','signal_open_ms':t,
            'reference_close':100.,'stop':97.,'take':106.}

def book(spread=4,depth=1200):
    return {'status':'OK','observed_ms':BASE+2000,'spread_bps':spread,
            'bid_depth_within_0_5pct_usdt':depth,
            'ask_depth_within_0_5pct_usdt':depth,
            'buy_sweep_cost_bps':5.,'sell_sweep_cost_bps':5.}

class SignalSelectorTests(unittest.TestCase):
    def setUp(self):
        self.t=BASE+F
        self.h=[candle(self.t-29*H+i*H,100.,300. if i==29 else 100.)
                for i in range(30)]
        self.btc=[candle(self.t-30*F+i*F,100.+i*.1)
                  for i in range(31)]
        self.market={('ETH','1h'):self.h,('BTC','4h'):self.btc}
        self.now=self.t+H+10000

    def test_research_quality_is_not_probability_or_trade(self):
        s=screen([candidate(self.t)],self.market,{'ETH':book()}, {'trades':[]},self.now)
        self.assertEqual(s['candidates_evaluated'],1)
        r=s['all'][0]
        self.assertEqual(r['status'],'RESEARCH_SHORTLIST_NOT_LIVE')
        self.assertGreaterEqual(r['quality_checks_passed'],3)
        self.assertFalse(r['live_allowed'])
        self.assertEqual(r['technical']['volume_confirmation'],True)
        self.assertIn('Book observed after close',r['book_timing_note'])

    def test_unverified_or_thin_book_cannot_be_called_validated(self):
        self.assertEqual(screen([candidate(self.t)],self.market,{}, {'trades':[]},self.now)['all'][0]['status'],
                         'EXECUTION_DATA_UNVERIFIED')
        for b in [book(spread=35),book(depth=300)]:
            status=screen([candidate(self.t)],self.market,{'ETH':b},{'trades':[]},self.now)['all'][0]['status']
            self.assertEqual(status,'EXECUTION_WATCH_RISK')

    def test_open_direction_exposure_downgrades(self):
        trades=[{'status':'open','side':'LONG','symbol':sym} for sym in ('BTC','SOL','XRP')]
        report=screen([candidate(self.t)],self.market,{'ETH':book()},
                      {'trades':trades},self.now)
        self.assertEqual(report['all'][0]['status'],'DIRECTIONAL_EXPOSURE_WATCH')

    def test_future_btc_bar_cannot_change_past_signal_score(self):
        base=screen([candidate(self.t)],self.market,{}, {'trades':[]},self.now)
        # Future BTC bar has a huge plunge, but it closed after signal.
        modified=dict(self.market)
        modified[('BTC','4h')]=self.btc+[candle(self.t+F,1.)]
        future=screen([candidate(self.t)],modified,{}, {'trades':[]},self.now)
        self.assertEqual(base['all'][0]['technical']['btc_4h_regime'],
                         future['all'][0]['technical']['btc_4h_regime'])
        self.assertEqual(base['all'][0]['quality_checks_passed'],
                         future['all'][0]['quality_checks_passed'])

    def test_missing_signal_bar_not_falsely_checked(self):
        c=candidate(self.t);c['signal_open_ms']=self.t+H
        s=screen([c],self.market,{'ETH':book()}, {'trades':[]},self.now+H)
        self.assertEqual(s['all'][0]['status'],'MISSING_OR_STALE_NATIVE_SIGNAL_BAR')

    def test_duplicate_candidate_deduplicated(self):
        c=candidate(self.t)
        self.assertEqual(screen([c,c],self.market,{}, {'trades':[]},self.now)['candidates_evaluated'],1)

    def test_market_data_not_mutated(self):
        self.assertIn('EMA_PULLBACK_LONG_1H',HOLDS)
        before=len(self.h)
        screen([candidate(self.t)],self.market,{}, {'trades':[]},self.now)
        self.assertEqual(before,len(self.h))
