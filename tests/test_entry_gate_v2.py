"""Shadow-entry research tests: no future data, no changes to raw PAPER."""
import copy
import unittest
from entry_gate_v2 import evaluate

H=3_600_000
F=4*H


def bars(step, count, start, delta, volume=100):
    out=[]
    for i in range(count):
        close=start+delta*i
        out.append({'t':i*step,'o':close-.2,'h':close+.6,
                    'l':close-.6,'c':close,'v':volume})
    return out


class EntryGateV2Tests(unittest.TestCase):
    def setUp(self):
        self.hourly=bars(H,80,110.,.05)
        self.hourly[-1]['v']=180.
        self.btc4=[{**r, 't':r['t']-20*F} for r in bars(F,40,80.,.8)]
        self.alt4=[{**r, 't':r['t']-20*F} for r in bars(F,40,90.,.5)]
        self.market={('TEST','1h'):self.hourly,
                     ('TEST','4h'):self.alt4,
                     ('BTC','4h'):self.btc4}
        close=self.hourly[-1]['c']
        self.candidate={'strategy':'WATCH_PHOENIX_NO_BTC_PROXY_LONG_1H',
                        'symbol':'TEST','frame':'1h','side':'LONG',
                        'source':'BingX','signal_open_ms':self.hourly[-1]['t'],
                        'reference_close':close,'stop':close-1.5,'take':close+2.25}

    def test_pass_requires_reclaim_and_bull_btc(self):
        result=evaluate(self.candidate,self.market)
        self.assertEqual(result['status'],'PASS_SHADOW')
        self.assertFalse(result['uses_future_bars'])
        self.assertFalse(result['live_allowed'])

    def test_bear_btc_blocks_phoenix(self):
        m=dict(self.market)
        m[('BTC','4h')]=[{**r,'t':r['t']-20*F} for r in bars(F,40,130.,-.8)]
        result=evaluate(self.candidate,m)
        self.assertEqual(result['status'],'REJECT_SHADOW')
        self.assertIn('BTC_4H_REGIME_OPPOSES_SIDE',result['reasons'])

    def test_falling_knife_without_hourly_reclaim_is_rejected(self):
        m=dict(self.market)
        weak=bars(H,80,120.,-.06)
        weak[-1]['v']=200.
        m[('TEST','1h')]=weak
        c=dict(self.candidate)
        c['reference_close']=weak[-1]['c']
        c['stop']=weak[-1]['c']-1.5
        self.assertIn('PHOENIX_NO_SUSTAINED_RECLAIM',
                      evaluate(c,m)['reasons'])

    def test_later_future_candles_cannot_change_signal_label(self):
        original=evaluate(self.candidate,self.market)
        m=copy.deepcopy(self.market)
        for key,step in ((('TEST','1h'),H),(('TEST','4h'),F),
                         (('BTC','4h'),F)):
            last=m[key][-1]
            m[key].append({'t':last['t']+step,'o':3,'h':10,'l':1,
                           'c':9,'v':10000})
        self.assertEqual(original,evaluate(self.candidate,m))

    def test_missing_btc_context_is_unverified_not_loss(self):
        m=dict(self.market)
        del m[('BTC','4h')]
        result=evaluate(self.candidate,m)
        self.assertEqual(result['status'],'UNVERIFIED_SHADOW')
        self.assertFalse('REJECT_SHADOW'==result['status'])


if __name__=='__main__':
    unittest.main()
