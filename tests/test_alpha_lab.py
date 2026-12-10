"""Impulse lab features are point-in-time and forward outcomes are delayed.

Tests are synthetic demonstrations, NOT evidence of profitability on BingX.
"""
import unittest
from alpha_lab import (_features,retrospective_impulses,prospective_impulses,
                       failing_setups,regime_audit,execution_stress,evaluate_all,
                       HOUR,MOVE_THRESHOLD)
BASE=1800000000000
BASE-=BASE%HOUR

def rows(n=90,price=100.,start=BASE,step=HOUR):
    return [{'t':start+i*step,'o':price,'h':price+1,'l':price-1,
             'c':price,'v':100.} for i in range(n)]

class AlphaLabTests(unittest.TestCase):
    def test_features_never_look_at_future_candles(self):
        candles=rows(70)
        idx=30
        candles[idx]['v']=300.
        before=_features(candles,idx,{})
        candles[idx+1]['v']=9999999.
        candles[idx+1]['c']=1_000_000.
        after=_features(candles,idx,{})
        self.assertEqual(before,after)
        self.assertTrue(before['flags']['VOLUME_SPIKE'])
        self.assertFalse(before['flags']['RELATIVE_STRENGTH'])

    def test_retrospective_only_labels_using_later_closed_1h_candles(self):
        candles=rows(155)
        for i in range(45,155):
            candles[i]['c']=100+(i-45)*1.6
            candles[i]['o']=candles[i]['c']
            candles[i]['h']=candles[i]['c']+1
            candles[i]['l']=candles[i]['c']-1
        report=retrospective_impulses({('TEST','1h'):candles,
                                       ('BTC','1h'):rows(155)})
        self.assertEqual(report['status'],'RETROSPECTIVE_TIME_SPLIT_NOT_PROSPECTIVE_PROOF')
        self.assertGreater(report['sampled_anchors'],30)
        self.assertIn('BREAKOUT_VOLUME',report['patterns'])
        self.assertFalse(report['never_auto_trade'] is False)
        self.assertGreaterEqual(report['purge_hours'],4)

    def test_forward_label_unavailable_at_registration(self):
        series=rows(32)
        anchor=series[-1]['t']
        now=anchor+HOUR+10_000
        market={('BTC','1h'):series}
        state={}
        first=prospective_impulses(market,state,now,symbols=('BTC',))
        self.assertEqual(first['registered_this_cycle'],1)
        self.assertEqual(first['resolved_total'],0)
        self.assertNotIn('label',state['alpha_impulse_pending'][0])
        # Re-running same candle must never duplicate a sample.
        second=prospective_impulses(market,state,now+2000,symbols=('BTC',))
        self.assertEqual(second['registered_this_cycle'],0)
        later=rows(37)
        target=next(x for x in later if x['t']==anchor+4*HOUR)
        target['c']=110.
        target['h']=111.
        target['l']=109.
        report=prospective_impulses({('BTC','1h'):later},
                                   state,later[-1]['t']+HOUR+10_000,
                                   symbols=('BTC',))
        self.assertEqual(report['resolved_total'],1)
        self.assertEqual(state['alpha_impulse_outcomes'][0]['label'],'UP_5PCT')
        self.assertEqual(state['alpha_impulse_outcomes'][0]['signal_close_ms'],
                         anchor+HOUR)
        self.assertGreaterEqual(state['alpha_impulse_outcomes'][0]['outcome_close_ms'],
                                anchor+5*HOUR)

    def test_controls_tracked_even_with_no_pattern(self):
        market={('BTC','1h'):rows(34)}
        state={}
        prospective_impulses(market,state,market[('BTC','1h')][-1]['t']+HOUR+10000,
                            symbols=('BTC',))
        self.assertEqual(len(state['alpha_impulse_pending']),1)
        self.assertTrue(all(not flag for flag in
                            state['alpha_impulse_pending'][0]['features']['flags'].values()))

    def test_failed_signal_audit_retains_legacy_tag(self):
        r={'trades':[{'strategy':'A','status':'closed','net_r':-1.2,'reason':'stop'},
                     {'strategy':'A','status':'closed','net_r':1.5,'reason':'take',
                      'entry_policy':'OBSERVED_NEXT_FUTURE_OPEN'}]}
        stats=failing_setups(r)
        self.assertEqual(stats['failure_reason_counts']['stop'],1)
        self.assertEqual(stats['by_model']['A']['legacy_unverified_entry'],1)
        self.assertTrue(stats['no_automatic_rule_optimization'])

    def test_regime_uses_only_btc_bars_closed_before_signal(self):
        step=4*HOUR
        bars=rows(32,step=step)
        bars[-1]['c']=10000.
        event_t=bars[-2]['t']
        journal={'trades':[{'strategy':'A','status':'closed','net_r':1.,
                            'frame':'4h','signal_open_ms':event_t}]}
        past=regime_audit({('BTC','4h'):bars},journal)
        # Future 4H bar close doesn't change regime at past signal close.
        bars[-1]['c']=.01
        future=regime_audit({('BTC','4h'):bars},journal)
        self.assertEqual(past['by_model'],future['by_model'])
        self.assertFalse(future['live_allowed'])

    def test_extra_fee_stress_is_stricter_than_baseline(self):
        journal={'trades':[
           {'strategy':'A','entry_policy':'OBSERVED_NEXT_FUTURE_OPEN',
            'status':'closed','net_r':1.,'entry':100.,'exit':102.,'stop':98.,
            'signal_open_ms':BASE,'frame':'1h','registered_at_ms':BASE+HOUR+1000,
            'entry_ms':BASE+2*HOUR},
           {'strategy':'A','status':'closed','net_r':10000.,'entry':100.,'exit':100.,
            'stop':90.}]}
        report=execution_stress(journal)
        m=report['by_model']['A']
        self.assertEqual(m['closed'],1)
        self.assertEqual(report['legacy_trades_excluded'],1)
        self.assertLess(m['stress']['50bps_extra_each_side_net_r'],
                        m['stress']['15bps_extra_each_side_net_r'])
        self.assertLess(m['stress']['15bps_extra_each_side_net_r'],
                        m['baseline_net_r'])

    def test_all_four_arms_present(self):
        result=evaluate_all({}, {'trades':[]}, {}, BASE)
        self.assertEqual(result['status'],'FOUR_RESEARCH_ARMS_PAPER_ONLY')
        self.assertEqual(result['impulse_precursors_prospective']['resolved_total'],0)
        self.assertFalse(result['live_enabled'])
