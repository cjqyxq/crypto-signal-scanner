"""PIT OI tests: post-close data never becomes retroactive PAPER."""
import unittest
from oi_research import parse,record,evaluate,MODELS,HOUR
from research_probes import _candidate
from paper_journal import HOLDS

class OIResearchTests(unittest.TestCase):
    def test_response_requires_correct_symbol_and_timestamp(self):
        now=1800000000000
        doc={'code':0,'data':{'symbol':'ETH-USDT','openInterest':'1234.5','time':now-1000}}
        self.assertEqual(parse(doc,'ETH',now)['open_interest_base'],1234.5)
        with self.assertRaises(ValueError):parse(doc,'BTC',now)
        doc['data']['time']=now-700000
        with self.assertRaises(ValueError):parse(doc,'ETH',now)

    def test_retroactive_entry_is_prohibited(self):
        base=1800000000000
        base-=base%HOUR
        rows=[{'t':base+i*HOUR,'o':100,'h':102,'l':99,'c':101,'v':100} for i in range(100)]
        market={('TEST','1h'):rows}
        close=rows[-1]['t']+HOUR
        state={'oi_history':{'TEST':[
            {'observed_ms':close+1000,'exchange_ms':close+1000,'open_interest_base':100},
            {'observed_ms':close+920000,'exchange_ms':close+920000,'open_interest_base':103}]}}
        signals,checks=evaluate('TEST',market,state,_candidate)
        self.assertEqual(signals,[])
        self.assertTrue(all(x=='INSUFFICIENT_OBSERVATIONS' for x in checks.values()))

    def test_all_oi_models_are_paper_whitelisted(self):
        self.assertTrue(set(MODELS).issubset(HOLDS))

    def test_record_monotone_and_bounded(self):
        state={}
        now=1800000000000
        first={'observed_ms':now,'exchange_ms':now-1000,'open_interest_base':10}
        self.assertTrue(record(state,'ETH',first,now))
        self.assertFalse(record(state,'ETH',first,now))
