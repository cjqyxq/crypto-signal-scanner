"""Scanner must disclose coverage, never silently omit requested strategies."""
import unittest
from research_probes import latest, NAMES
from strategy_coverage import report, RESEARCH_NOT_RECONSTRUCTED
from paper_journal import register
from strategy_quarantine import DISABLED as DISABLED_STRATEGIES, status as quarantine_status

H=3_600_000
T=1_800_000_000_000

def bar(t,c=100.,v=100.):
    return {'t':t,'o':c,'h':c+1,'l':c-1,'c':c,'v':v}

class StrategyCoverageTests(unittest.TestCase):
    def test_missing_market_is_reported_not_zero_signal(self):
        setups,diagnostics=latest('TEST',{})
        self.assertEqual(setups,[])
        self.assertEqual(set(diagnostics),set(NAMES))
        self.assertTrue(all(x.startswith('NATIVE_') for x in diagnostics.values()))

    def test_inventory_discloses_unimplemented_rules(self):
        checks=[{'strategy':'KASKAD_SHORT_1H','status':'UNVERIFIED_CMC_RANK_STALE'},
                {'strategy':'REVERSAL_LONG_4H_BINGX','status':'WAITING_NEXT_4H_CLOSE'}]
        rows=report({},[],{'trades':[]},{},{},checks,{})
        by={z['strategy']:z for z in rows}
        for k in NAMES:
            expected=quarantine_status(k) if k in DISABLED_STRATEGIES else 'DATA_UNAVAILABLE'
            self.assertEqual(by[k]['status'],expected)
        self.assertEqual(by['KASKAD_SHORT_1H']['status'],'UNVERIFIED_CMC_RANK_STALE')
        self.assertEqual(by['TOP_TRADERS_64_GRID']['status'],'NOT_CHECKED_RULES_UNAVAILABLE')
        for k in RESEARCH_NOT_RECONSTRUCTED:
            self.assertNotEqual(by[k]['status'],'CHECKED_NO_SIGNAL')

    def test_new_paper_strategies_are_whitelisted(self):
        for name,side in (
            ('LEADER_RELATIVE_STRENGTH_PROXY_LONG_1H','LONG'),
            ('BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H','SHORT'),
            ('BOUNCE_RESISTANCE_CONFIRMED_PROXY_SHORT_1H','SHORT'),
            ('MTF_ALIGNED_TREND_PROXY_LONG_15M','LONG'),
            ('MTF_ALIGNED_TREND_PROXY_SHORT_15M','SHORT')):
            t=T-(T%(900_000 if '15M' in name else H))
            stop=95 if side=='LONG' else 105
            take=107.5 if side=='LONG' else 92.5
            c={'symbol':'TEST','frame':'15m' if '15M' in name else '1h',
               'source':'BingX','side':side,'strategy':name,
               'signal_open_ms':t,'reference_close':100.,'stop':stop,'take':take}
            j={'trades':[]}
            self.assertTrue(register(j,c))
            self.assertFalse(register(j,c))
            self.assertEqual(j['trades'][0]['status'],'pending')
            c['source']='Binance'
            self.assertFalse(register({'trades':[]},c))
