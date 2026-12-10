"""Regression: screen must be pre-outcome, cohort data immutable and uncalibrated."""
import unittest
from signal_cohort_eval import evaluate

def screen(idx,status,t=2000):
    return {'id':idx,'status':status,'screen_observed_ms':t}

def paper(idx,ret,status='closed',entry=3000,exit=4000,model='A'):
    return {'id':idx,'status':status,'net_r':ret,'entry_ms':entry,
            'exit_ms':exit,'strategy':model,
            'entry_policy':'OBSERVED_NEXT_FUTURE_OPEN'}

class CohortTests(unittest.TestCase):
    def test_matching_pre_outcome_and_original_journal_untouched(self):
        history={'records':[screen('A:1','RESEARCH_SHORTLIST_NOT_LIVE'),
                            screen('B:1','EXECUTION_DATA_UNVERIFIED')]}
        journal={'trades':[paper('A:1',1.2),paper('B:1',-1.1),paper('Z:1',100.0)]}
        report=evaluate(history,journal)
        self.assertEqual(report['shortlist']['closed'],1)
        self.assertEqual(report['other_screened']['closed'],1)
        self.assertEqual(report['baseline_screened_only']['net_r'],.1)
        self.assertEqual(report['screens_at_or_after_entry_excluded'],0)
        self.assertEqual(report['status'],'INSUFFICIENT_SCREENED_PROSPECTIVE_SAMPLE')
        self.assertFalse(report['causal_improvement_claim'])
        self.assertEqual(journal['trades'][-1]['net_r'],100.0)

    def test_legacy_and_post_entry_excluded(self):
        h={'records':[screen('L','RESEARCH_SHORTLIST_NOT_LIVE'),
                      screen('T','RESEARCH_SHORTLIST_NOT_LIVE',t=3500)]}
        old=paper('L',100.)
        old.pop('entry_policy')
        j={'trades':[old,paper('T',100.)]}
        z=evaluate(h,j)
        self.assertEqual(z['legacy_unobserved_entry_excluded'],1)
        self.assertEqual(z['screens_at_or_after_entry_excluded'],1)
        self.assertEqual(z['shortlist']['closed'],0)

    def test_post_exit_score_does_not_leak(self):
        h={'records':[screen('P','RESEARCH_SHORTLIST_NOT_LIVE',t=4000)]}
        j={'trades':[paper('P',100.,exit=3000)]}
        z=evaluate(h,j)
        self.assertEqual(z['matched_trade_count'],0)
        self.assertEqual(z['screens_at_or_after_exit_excluded'],1)
        self.assertEqual(z['shortlist']['closed'],0)

    def test_freeze_first_screen_not_later_reclassification(self):
        h={'records':[screen('P','EXECUTION_DATA_UNVERIFIED',t=1500),
                      screen('P','RESEARCH_SHORTLIST_NOT_LIVE',t=2500)]}
        j={'trades':[paper('P',-1.)]}
        z=evaluate(h,j)
        self.assertEqual(z['other_screened']['closed'],1)
        self.assertEqual(z['shortlist']['closed'],0)

    def test_unregistered_and_unclosed_are_reported(self):
        h={'records':[screen('P','RESEARCH_SHORTLIST_NOT_LIVE'),
                      screen('Q','RESEARCH_SHORTLIST_NOT_LIVE')]}
        j={'trades':[paper('P',None,status='open')]}
        z=evaluate(h,j)
        self.assertEqual(z['unregistered_candidate_count'],1)
        self.assertEqual(z['shortlist']['pending_or_open'],1)
        self.assertIsNone(z['baseline_screened_only']['mean_net_r'])
