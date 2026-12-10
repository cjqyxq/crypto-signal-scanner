"""Regress two frozen VWAP market modes; no future candles or live trades."""
import copy
import unittest

from vwap_trend_modes import (
    evaluate, VERSION, VWAP_LONG, VWAP_SHORT, BTC_4H_MS
)
from signal_cohort_eval import evaluate as cohorts

Q = 15 * 60 * 1000
BASE = 1_800_000_000_000
BASE -= BASE % BTC_4H_MS


def bars(delta=1.0):
    return [{"t": BASE + i * BTC_4H_MS, "c": 100 + i * delta}
            for i in range(30)]


def candidate(side="LONG", signal_t=BASE + 30 * BTC_4H_MS):
    return {"strategy": VWAP_LONG if side == "LONG" else VWAP_SHORT,
            "frame": "15m", "side": side, "source": "BingX",
            "signal_open_ms": signal_t}


class VwapTrendModesTests(unittest.TestCase):
    def setUp(self):
        self.market = {("BTC", "4h"): bars(1.0)}

    def test_bull_only_long_and_bear_only_short(self):
        up_long = evaluate(candidate("LONG"), self.market)
        up_short = evaluate(candidate("SHORT"), self.market)
        self.assertEqual(up_long["status"], "PASS_TREND_MODE")
        self.assertEqual(up_long["mode"], "VWAP_LONG_UPTREND")
        self.assertEqual(up_short["status"], "REJECT_OPPOSITE_TREND")
        self.assertFalse(up_long["live_allowed"])
        bear = {("BTC", "4h"): bars(-1.0)}
        dn_short = evaluate(candidate("SHORT"), bear)
        self.assertEqual(dn_short["status"], "PASS_TREND_MODE")
        self.assertEqual(dn_short["mode"], "VWAP_SHORT_DOWNTREND")
        self.assertEqual(evaluate(candidate("LONG"), bear)["status"],
                         "REJECT_OPPOSITE_TREND")

    def test_flat_market_means_no_entry(self):
        market = {("BTC", "4h"): bars(0.0)}
        for side in ("LONG", "SHORT"):
            self.assertEqual(evaluate(candidate(side), market)["status"],
                             "PAUSE_NO_CLEAR_TREND")

    def test_missing_or_stale_4h_is_unverified(self):
        self.assertEqual(evaluate(candidate(), {("BTC", "4h"): bars()[:10]})["status"],
                         "UNVERIFIED_MODE")
        t = BASE + 36 * BTC_4H_MS
        self.assertEqual(evaluate(candidate(signal_t=t), self.market)["reason"],
                         "STALE_BTC_4H_BAR")

    def test_future_candles_do_not_change_frozen_label(self):
        before = copy.deepcopy(self.market)
        base = evaluate(candidate(), before)
        before[("BTC", "4h")].append(
            {"t": BASE + 30 * BTC_4H_MS, "c": 0.001})
        self.assertEqual(base, evaluate(candidate(), before))
        self.assertEqual(len(self.market[("BTC", "4h")]), 30)

    def test_only_vwap_exact_ids_in_scope(self):
        c = candidate()
        c["strategy"] = "EMA_PULLBACK_LONG_1H"
        self.assertEqual(evaluate(c,self.market)["status"], "NOT_IN_VWAP_SCOPE")
        c = candidate()
        c["side"] = "SHORT"
        self.assertEqual(evaluate(c,self.market)["status"], "UNVERIFIED_MODE")

    def test_cohort_freezes_only_pre_entry_labels(self):
        def screen(key,status,observed=1000):
            return {"id":key,"screen_observed_ms":observed,
                    "status":"RESEARCH_ONLY",
                    "vwap_trend_mode_shadow":{
                        "status":status,"version":VERSION}}
        def trade(key,side,ret):
            return {"id":key,"status":"closed","net_r":ret,
                    "entry_ms":2000,"exit_ms":3000,
                    "entry_policy":"OBSERVED_NEXT_FUTURE_OPEN",
                    "strategy":VWAP_LONG if side=="LONG" else VWAP_SHORT}
        history = {"records":[
            screen("A","PASS_TREND_MODE"),
            screen("B","PASS_TREND_MODE"),
            screen("C","REJECT_OPPOSITE_TREND"),
            screen("D","PASS_TREND_MODE",observed=2100),
            {"id":"E","screen_observed_ms":1000,"status":"RESEARCH_ONLY"}]}
        journal = {"trades":[
            trade("A","LONG",1.5),trade("B","SHORT",1.0),
            trade("C","LONG",-1.1),trade("D","SHORT",99.),
            trade("E","LONG",99.)]}
        saved=copy.deepcopy(journal)
        result=cohorts(history,journal)["vwap_trend_modes_shadow_comparison"]
        self.assertEqual(result["pass"]["closed"],2)
        self.assertEqual(result["pass"]["net_r"],2.5)
        self.assertEqual(result["reject"]["net_r"],-1.1)
        self.assertEqual(result["by_side"][VWAP_LONG]["PASS_TREND_MODE"]["closed"],1)
        self.assertEqual(result["by_side"][VWAP_SHORT]["PASS_TREND_MODE"]["closed"],1)
        self.assertEqual(result["historical_first_screens_without_frozen_trend_mode"],1)
        self.assertEqual(result["status"],"INSUFFICIENT_PROSPECTIVE_VWAP_TREND_SAMPLE")
        self.assertEqual(journal,saved)


if __name__ == "__main__":
    unittest.main()
