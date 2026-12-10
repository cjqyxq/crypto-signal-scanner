"""BingX full-universe discovery and extra PAPER strategy integrity."""
import unittest
from bingx_universe import extract_symbols, select, active_symbols
from extra_probes import latest, EXTRA_NAMES
from research_probes import _candidate
from paper_journal import HOLDS

class ExpandedResearchTests(unittest.TestCase):
    def test_bingx_contracts_only_and_rotation(self):
        response={'code':0,'data':[{'symbol':x} for x in
          ('BTC-USDT','ETH-USDT','SOL-USDT','AVAX-USDT','ADA-USDT','NEAR-USDT','ABC-USDT','XYZ-USDT','ETH-USDC')]}
        self.assertEqual(len(extract_symbols(response)),8)
        state={}
        all_seen=set()
        for _ in range(5):
            symbols,stats=select(response,state,core=['BTC','ETH'],rotating=2)
            self.assertEqual(symbols[:2],['BTC','ETH'])
            self.assertEqual(stats['total_listed_usdt'],8)
            all_seen.update(symbols)
        self.assertEqual(len(all_seen),8)

    def test_outstanding_paper_positions_are_always_checked(self):
        contract_names=['BTC','ETH','AAA','BBB','CCC','DDD','EEE']
        doc={'code':0,'data':[{'symbol':x+'-USDT'} for x in contract_names]}
        pending={'trades':[{'symbol':'DDD','status':'pending'},
                           {'symbol':'EEE','status':'pending_entry'},
                           {'symbol':'AAA','status':'closed'}]}
        pinned=active_symbols(pending)
        self.assertEqual(pinned,['DDD','EEE'])
        state={}
        for _ in range(6):
            chosen,info=select(doc,state,core=['BTC','ETH'],rotating=2,pinned=pinned)
            self.assertIn('DDD',chosen)
            self.assertIn('EEE',chosen)
            self.assertEqual(info['active_paper_pinned_count'],2)
            self.assertEqual(len(chosen),4)
        # If there are more outstanding positions than the normal scan budget,
        # preserve them and expose the budget excess instead of silently losing them.
        chosen,info=select(doc,{},core=['BTC'],rotating=1,pinned=['AAA','BBB','CCC'])
        self.assertTrue(info['priority_exceeds_normal_budget'])
        self.assertTrue({'AAA','BBB','CCC'}.issubset(chosen))

    def test_missing_pinned_listing_is_reported(self):
        doc={'code':0,'data':[{'symbol':'BTC-USDT'}]}
        chosen,info=select(doc,{},core=['BTC'],rotating=2,pinned=['DELISTED'])
        self.assertEqual(info['active_paper_not_listed'],['DELISTED'])

    def test_missing_bingx_native_data_does_not_fake_candidates(self):
        entries,states=latest('TEST',{},_candidate)
        self.assertEqual(entries,[])
        self.assertEqual(set(states),set(EXTRA_NAMES))
        self.assertTrue(all(x=='NATIVE_DATA_MISSING' for x in states.values()))

    def test_all_research_hypotheses_are_paper_only(self):
        self.assertTrue(set(EXTRA_NAMES).issubset(HOLDS))
        self.assertTrue(all(HOLDS[name]>0 for name in EXTRA_NAMES))
