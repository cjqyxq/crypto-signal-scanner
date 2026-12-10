"""Prospective 4H WEAK SHORT parity/guard tests, synthetic only."""
import unittest
from unittest.mock import patch
from indicator_backtest import START,STEP
from weak_short_paper import latest,NAMES,HOLD_BARS,SLIPPAGE_EACH_SIDE
from paper_journal import HOLDS,register,advance

BASE=int(START.timestamp()*1000)
N=240
def bars():
    return [{'t':BASE+i*STEP,'o':100.,'h':101.,'l':99.,'c':100.,
             'v':100.} for i in range(N)]

def matching_market():
    btc=bars();alt=bars()
    btc[-1].update(o=100.,h=101.,l=98.,c=99.)
    alt[-1].update(o=95.,h=96.,l=92.,c=94.,v=200.)
    return {('BTC','4h'):btc,('ETH','4h'):alt}

def indicator_result(rows):
    # Signal-time indicator values are PREDEFINED synthetic, not a fit.
    result={'atr':[3.]*N,'ema50':[100.]*N,
            'ema200':[100.]*N,'adx':[25.]*N,'rsi':[42.]*N}
    return result

class WeakShortPaperTests(unittest.TestCase):
    def test_three_variants_registered_and_slippage_is_historical_20bps(self):
        m=matching_market()
        with patch('weak_short_paper.indicators',side_effect=indicator_result):
            trades,states=latest('ETH',m)
        self.assertEqual(len(NAMES),3)
        self.assertEqual(len(trades),3)
        self.assertTrue(all(states[n]=='CANDIDATE' for n in NAMES))
        self.assertTrue(all(x['side']=='SHORT' and x['source']=='BingX'
                            and x['frame']=='4h' for x in trades))
        self.assertTrue(all(x['paper_slippage_each_side']==.002 for x in trades))
        self.assertTrue(all(n in HOLDS for n in NAMES))  # PUBLIC: scanner.py подменяет сроки на time_exit (settings.json), поэтому только наличие
        self.assertTrue(all(x['take']<x['reference_close']<x['stop'] for x in trades))

    def test_volume_guard_rejected_without_hiding_raw_control(self):
        m=matching_market()
        m[('ETH','4h')][-1]['v']=145.
        with patch('weak_short_paper.indicators',side_effect=indicator_result):
            trades,states=latest('ETH',m)
        self.assertEqual([z['strategy'] for z in trades],list(NAMES[:2]))
        self.assertEqual(states[NAMES[2]],'FILTER_REJECTED')

    def test_only_closed_aligned_native_candles(self):
        m=matching_market()
        m[('ETH','4h')][-1]['t']+=STEP
        x,state=latest('ETH',m)
        self.assertEqual(x,[])
        self.assertEqual(set(state.values()),{'NATIVE_UNALIGNED'})
        self.assertEqual(latest('BTC',m)[0],[])
        del m[('ETH','4h')]
        self.assertEqual(latest('ETH',m)[0],[])

    def test_journal_does_not_retro_fill_and_bills_20bps_per_side(self):
        m=matching_market()
        with patch('weak_short_paper.indicators',side_effect=indicator_result):
            items,_=latest('ETH',m)
        c=items[0]
        t=c['signal_open_ms']
        c['registered_at_ms']=t+STEP+120000
        book={'trades':[]}
        self.assertTrue(register(book,c))
        r=book['trades'][0]
        self.assertEqual(r['slippage_each_side'],.002)
        self.assertEqual(r['earliest_entry_ms'],t+2*STEP)
        self.assertEqual(r['status'],'pending')
        # Other signal by same model and coin while outstanding: no overlap.
        overlapping={**c,'signal_open_ms':t+STEP,
                     'registered_at_ms':t+2*STEP+120000}
        self.assertFalse(register(book,overlapping))
        nextbar={'t':t+STEP,'o':94.,'h':96.,'l':92.,'c':94.,'v':100.}
        futurebar={'t':t+2*STEP,'o':94.,'h':95.,'l':93.,'c':94.,'v':100.}
        advance(book,{('ETH','4h'):[nextbar]})
        self.assertEqual(r['status'],'pending')
        advance(book,{('ETH','4h'):[nextbar,futurebar]})
        self.assertEqual(r['status'],'open')
        self.assertAlmostEqual(r['entry'],94.*(1-.002),places=5)

    def test_real_indicator_path_runs_without_external_keys(self):
        m=matching_market()
        candidates,states=latest('ETH',m)
        self.assertIsInstance(candidates,list)
        self.assertEqual(len(states),3)
        self.assertTrue(all(x['source']=='BingX' for x in candidates))
