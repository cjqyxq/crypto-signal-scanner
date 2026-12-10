"""V3 shadow-only filter: point-in-time, no hindsight, data-quality gates."""
import copy
import unittest
from weak_entry_v3 import evaluate, VERSION

H=3_600_000
F=4*H


def series(step,count,first_t,start,slope):
    out=[]
    for i in range(count):
        c=start+slope*i
        out.append({'t':first_t+i*step,'o':c+.2,'h':c+.4,
                    'l':c-.4,'c':c,'v':100.})
    return out


class WeakEntryV3Tests(unittest.TestCase):
    def setUp(self):
        h=series(H,80,0,120.,-.05)
        h[-1]['c']=h[-2]['c']-.6
        h[-1]['o']=h[-1]['c']+.2
        h[-1]['h']=h[-1]['c']+.4
        h[-1]['l']=h[-1]['c']-.4
        h[-1]['v']=180.
        btc=series(F,40,-20*F,150.,-.45)
        alt=series(F,40,-20*F,160.,-.55)
        self.market={('TEST','1h'):h,('TEST','4h'):alt,('BTC','4h'):btc}
        self.candidate={
            'strategy':'EMA_PULLBACK_SHORT_1H',
            'source':'BingX','symbol':'TEST','side':'SHORT','frame':'1h',
            'signal_open_ms':h[-1]['t'],'reference_close':h[-1]['c'],
            'stop':h[-1]['c']+2.0,'take':h[-1]['c']-3.0}

    def test_ema_short_with_closed_rejection_can_pass(self):
        x=evaluate(self.candidate,self.market)
        self.assertEqual(x['status'],'PASS_SHADOW_V3',x)
        self.assertEqual(x['version'],VERSION)
        self.assertFalse(x['no_live_orders'] is False)

    def test_weak_volume_is_rejected(self):
        m=copy.deepcopy(self.market)
        m[('TEST','1h')][-1]['v']=90.
        x=evaluate(self.candidate,m)
        self.assertEqual(x['status'],'REJECT_SHADOW_V3')
        self.assertIn('VOLUME_BELOW_1_2X',x['reasons'])

    def test_btc_bull_is_rejected_for_short(self):
        m=copy.deepcopy(self.market)
        m[('BTC','4h')]=series(F,40,-20*F,150.,.45)
        x=evaluate(self.candidate,m)
        self.assertEqual(x['status'],'REJECT_SHADOW_V3')
        self.assertIn('BTC_4H_NOT_BEAR',x['reasons'])

    def test_future_data_cannot_change_frozen_screen(self):
        before=evaluate(self.candidate,self.market)
        m=copy.deepcopy(self.market)
        for k,step in ((('TEST','1h'),H),(('TEST','4h'),F),
                       (('BTC','4h'),F)):
            last=m[k][-1]
            m[k].append({'t':last['t']+step,'o':500,'h':600,
                         'l':1,'c':550,'v':100000})
        self.assertEqual(before,evaluate(self.candidate,m))

    def test_missing_btc_returns_unverified(self):
        m=copy.deepcopy(self.market)
        m[('BTC','4h')]=[]
        self.assertEqual(evaluate(self.candidate,m)['status'],'UNVERIFIED_V3')

    def test_other_strategies_are_not_v3_relabelled(self):
        c=dict(self.candidate,strategy='ROLLING_VWAP_REV_LONG_15M')
        self.assertEqual(evaluate(c,self.market)['status'],'NOT_IN_WEAK_V3_SCOPE')


if __name__=='__main__':
    unittest.main()
