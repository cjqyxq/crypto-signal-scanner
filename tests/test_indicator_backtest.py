"""Synthetic tests of indicator backtest structure (not market evidence)."""
import unittest
from indicator_backtest import (indicators,signals,simulate,net_r,metrics,
                                backtest,period,STEP,START,VALID,OOS,END,
                                RULES,atr_adx)

BASE=int(START.timestamp()*1000)

def candles(n=300,price=100.):
    return [{'t':BASE+i*STEP,'o':price,'h':price+2,
             'l':price-2,'c':price,'v':100.} for i in range(n)]

class IndicatorsBacktestTests(unittest.TestCase):
    def test_all_rules_fixed(self):
        self.assertEqual(len(RULES),12)
        self.assertIn('MACD_ADX25_LONG',RULES)
        self.assertIn('BB20_REENTRY_SHORT',RULES)

    def test_indicator_values_no_future_leakage(self):
        rows=candles()
        i=240
        rows[i]['c']=110.
        first=signals(rows,indicators(rows),i)
        rows[i+1]['c']=900.
        rows[i+1]['v']=9999999.
        second=signals(rows,indicators(rows),i)
        self.assertEqual(first,second)

    def test_sl_first_both_hit_and_next_bar_fill(self):
        rows=candles(260)
        rows[251].update(o=101.,h=119.,l=89.,c=112.)
        r=simulate(rows,250,1,95.,111.)
        self.assertEqual(r['entry'],101.)
        self.assertEqual(r['exit'],95.)
        self.assertEqual(r['reason'],'STOP_FIRST')

    def test_stop_gap_worse_execution(self):
        rows=candles(260)
        rows[251].update(o=100.,h=101.,l=99.,c=100.)
        rows[252].update(o=90.,h=91.,l=89.,c=90.)
        r=simulate(rows,250,1,95.,111.)
        self.assertEqual(r['exit'],90.)

    def test_wide_slippage_reduces_profit(self):
        tr={'side':1,'entry':100.,'exit':105.,'stop':95.}
        self.assertGreater(net_r(tr,.0005),net_r(tr,.002))
        self.assertGreater(net_r(tr,.002),net_r(tr,.005))

    def test_split_points(self):
        self.assertEqual(period(int(START.timestamp()*1000)),'TRAIN')
        self.assertEqual(period(int(VALID.timestamp()*1000)),'VALID')
        self.assertEqual(period(int(OOS.timestamp()*1000)),'OOS')
        self.assertGreater(END,OOS)

    def test_constant_bars_no_spurious_trades(self):
        data=candles(420)
        self.assertEqual(backtest('TEST',data),[])
        self.assertEqual(metrics([])['n'],0)
        self.assertIsNone(metrics([])['pf'])

    def test_adx_not_available_until_warmup(self):
        vals=candles(60)
        atr,adx=atr_adx(vals)
        self.assertTrue(all(v is None for v in adx[:27]))
        self.assertTrue(adx[30] is not None)
