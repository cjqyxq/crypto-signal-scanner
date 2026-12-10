"""Regression: WATCH screening must create prospective PAPER trades, never live orders."""
import unittest
from watch_followup import evaluate
from paper_journal import register, advance, summary

H=3600000
F=4*H
T=1_800_000_000_000

def bar(t, c=100., v=100., o=None, h=None, l=None):
    o = c if o is None else o
    return {'t':t,'o':o,'h':max(c,o)+1 if h is None else h,
            'l':min(c,o)-1 if l is None else l,'c':c,'v':v}

class WatchPaperTests(unittest.TestCase):
    def setup_case(self):
        bars=[bar(T+i*H) for i in range(80)]
        bars[-1]=bar(T+79*H,94.,300.,100.,101.,93.)
        btc=[bar(T+(i-60)*F,c=160-i) for i in range(61)]
        event={'bar_close_ms':T+80*H,'threshold_crossed_pct':10}
        state={'notified':{}}
        data={('TEST','1h'):bars,('BTC','4h'):btc}
        watches={'TEST':[('1h',event)]}
        return data,state,watches

    def test_short_signal_register_and_close_only_on_next_bar(self):
        data,state,watches=self.setup_case()
        rows, alerts, candidates=evaluate(watches,data,state,T+80*H)
        self.assertEqual(len(candidates),0) # WATCH has not had a subsequent closed 1H bar
        next_bar=bar(T+80*H,91.,300.,99.,100.,90.)
        data[('TEST','1h')].append(next_bar)
        rows, alerts, candidates=evaluate({},data,state,T+81*H)
        self.assertEqual(len(candidates),1)
        sig=candidates[0]
        self.assertEqual(sig['strategy'],'WATCH_CONTINUATION_PROXY_SHORT_1H')
        self.assertLess(sig['take'],sig['reference_close'])
        self.assertGreater(sig['stop'],sig['reference_close'])
        j={'trades':[]}
        self.assertTrue(register(j,sig))
        self.assertFalse(register(j,sig))
        advance(j,data)
        self.assertEqual(j['trades'][0]['status'],'pending')
        future=bar(T+81*H,91.,100.,92.,93.,min(sig['take']-1,85.))
        data[('TEST','1h')].append(future)
        advance(j,data)
        self.assertEqual(j['trades'][0]['status'],'closed')
        self.assertEqual(j['trades'][0]['reason'],'take')
        score=summary(j)[sig['strategy']]
        self.assertEqual(score['closed'],1)
        self.assertGreater(score['net_r'],0)

    def test_no_btc_shadow_arm_registers_separately(self):
        data,state,watches=self.setup_case()
        # Keep BTC bearish, but confirm a bullish 3-bar breakout on a
        # completed 1H candle with sufficient volume.
        data[('TEST','1h')].append(bar(T+80*H,105.,300.,100.,106.,99.))
        rows,alerts,candidates=evaluate(watches,data,state,T+81*H)
        self.assertEqual([x['strategy'] for x in candidates],
                         ['WATCH_PHOENIX_NO_BTC_PROXY_LONG_1H'])
        self.assertFalse(rows[0]['btc_4h_above_ema20'])
        self.assertTrue(rows[0]['long_breakout_3bar'])
        self.assertTrue(rows[0]['long_volume_ge_1_2'])
        j={'trades':[]}
        self.assertTrue(register(j,candidates[0]))
        self.assertFalse(register(j,candidates[0]))
        self.assertEqual(j['trades'][0]['status'],'pending')

    def test_no_signal_without_followup_confirmation(self):
        data,state,watches=self.setup_case()
        data[('TEST','1h')].append(bar(T+80*H,100.,100.))
        rows,alerts,candidates=evaluate(watches,data,state,T+81*H)
        self.assertEqual(candidates,[])
        self.assertTrue(rows)
