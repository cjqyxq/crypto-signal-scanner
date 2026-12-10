"""Regression tests for frozen losing-model PAPER quarantine."""
import unittest
from strategy_quarantine import (VERSION, DISABLED, QUARANTINED, PAUSED,
    SPECIAL_PAUSED, PAPER_RECHECK_SHORT, filter_candidates, status, describe)
from strategy_coverage import report
from watch_followup import evaluate as watch_evaluate

class QuarantineTests(unittest.TestCase):
    def test_fixed_inventory_preserves_primary_models(self):
        self.assertEqual(DISABLED, (set(QUARANTINED)|set(PAUSED)|set(SPECIAL_PAUSED))-PAPER_RECHECK_SHORT)
        self.assertFalse(DISABLED & PAPER_RECHECK_SHORT)
        for name in ('EMA_PULLBACK_SHORT_1H','ROLLING_VWAP_REV_SHORT_15M',
                     'BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H',
                     'SMC_BOS_FVG_SHORT_15M','SMR_DERIV_SHORT_15M',
                     'KASKAD_SHORT_1H'):
            self.assertNotIn(name,DISABLED)
        self.assertIn('MTF_ALIGNED_TREND_PROXY_SHORT_15M',QUARANTINED)
        self.assertIn('ROLLING_VWAP_REV_LONG_15M',QUARANTINED)

    def test_filter_across_models_preserves_original_input(self):
        raw=[{'strategy':'EMA_PULLBACK_SHORT_1H','symbol':'ETH'},
             {'strategy':'ROLLING_VWAP_REV_LONG_15M','symbol':'BTC'},
             {'strategy':'WATCH_CONTINUATION_PROXY_SHORT_1H','symbol':'ETH'},
             {'strategy':'SMC_BOS_FVG_SHORT_15M','symbol':'SOL'},
             {'strategy':'REVERSAL_LONG_4H_BINGX','symbol':'BTC'}]
        kept,blocked=filter_candidates(raw)
        self.assertEqual([x['strategy'] for x in kept],
                         ['EMA_PULLBACK_SHORT_1H','WATCH_CONTINUATION_PROXY_SHORT_1H','SMC_BOS_FVG_SHORT_15M'])
        self.assertEqual(sum(blocked.values()),2)
        self.assertEqual(len(raw),5)
        self.assertEqual(filter_candidates(kept)[1],{})

    def test_coverage_retains_history_but_disables_new_candidates(self):
        journal={'trades':[{'strategy':'MTF_ALIGNED_TREND_PROXY_SHORT_15M',
                            'status':'closed'}]}
        rows=report({},[],journal,{},{},[],{})
        by={x['strategy']:x for x in rows}
        disabled=by['MTF_ALIGNED_TREND_PROXY_SHORT_15M']
        self.assertEqual(disabled['closed'],1)
        self.assertEqual(disabled['status'],'DATA_UNAVAILABLE')
        self.assertTrue(disabled['new_candidates_allowed'])
        self.assertEqual(status('MTF_ALIGNED_TREND_PROXY_SHORT_15M'),
                         'PAPER_RECHECK_ACTIVE_HISTORICAL_LOSSES_RETAINED')
        self.assertTrue(by['EMA_PULLBACK_SHORT_1H']['new_candidates_allowed'])

    def test_watch_retains_state_with_disabled_policy(self):
        s={'crash_followups':{}}
        rows,alerts,new=watch_evaluate({}, {}, s,1800000000000,
                                       disabled_models=DISABLED)
        self.assertEqual((rows,alerts,new),([],[],[]))
        self.assertEqual(s['crash_followups'],{})

    def test_cannot_call_small_negative_sample_proven(self):
        info=describe()
        self.assertEqual(info['version'],VERSION)
        self.assertTrue(info['not_permanent_proof_of_unprofitability'])
        self.assertTrue(info['existing_paper_trades_continue_settling'])
        self.assertNotEqual(status('SWEEP_REVERSAL_LONG_1H'),
                            status('MTF_ALIGNED_TREND_PROXY_SHORT_15M'))
