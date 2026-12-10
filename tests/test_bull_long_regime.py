"""Two separate post-confirmation LONG research modes, never backfilled."""
import unittest
from bull_long_regime import (
    VERSION,REVERSAL,UPTREND,ALIASES,ALIAS_HOLDS,
    identify,promote,promote_all,report)
from paper_journal import HOLDS,register,advance
from strategy_quarantine import DISABLED

F=14_400_000
Q=900_000
BASE=(1_800_000_000_000//F)*F


def btc(mode):
    prices=([145.0-i*.5 for i in range(58)]+[160.0,166.0]
            if mode=="reverse" else
            [100.0+i*.4 for i in range(60)] if mode=="up"
            else [160.0-i*.4 for i in range(60)])
    rows=[]
    for i,p in enumerate(prices):
        rows.append({"t":BASE+i*F,"o":p,"h":p+1,
                     "l":p-1,"c":p,"v":100.})
    return rows


def fixture(mode="up"):
    rows=btc(mode)
    t=rows[-1]["t"]+F
    candidate={"strategy":"ROLLING_VWAP_REV_LONG_15M",
        "source":"BingX","symbol":"ETH","frame":"15m","side":"LONG",
        "signal_open_ms":t,"reference_close":100.,"stop":98.,"take":104.}
    native=[{"t":t,"o":99.,"h":101.,"l":98.5,"c":100.,"v":200.}]
    market={("BTC","4h"):rows,("ETH","15m"):native}
    return candidate,market,t+Q


class BullLongResearchTests(unittest.TestCase):
    def test_existing_unfiltered_longs_remain_in_quarantine(self):
        for model in ("ROLLING_VWAP_REV_LONG_15M",
                      "MTF_ALIGNED_TREND_PROXY_LONG_15M",
                      "EMA_PULLBACK_LONG_1H"):
            self.assertIn(model,DISABLED)
        for alias in ALIAS_HOLDS:
            self.assertNotIn(alias,DISABLED)
            self.assertIn(alias,HOLDS)
        self.assertEqual(len(ALIAS_HOLDS),14)

    def test_rising_uptrend_creates_distinct_immutable_alias(self):
        c,m,cutoff=fixture("up")
        label=identify(m,cutoff)
        self.assertEqual(label["mode"],UPTREND,label)
        got,regime=promote(c,m)
        self.assertEqual(got["strategy"],ALIASES[UPTREND][c["strategy"]])
        self.assertEqual(regime["version"],VERSION)
        self.assertFalse(got["live_allowed"])
        self.assertEqual(got["original_quarantined_strategy"],c["strategy"])
        self.assertEqual(got["signal_open_ms"],c["signal_open_ms"])

    def test_reversal_requires_two_confirmed_bull_bars_after_bear(self):
        c,m,cutoff=fixture("reverse")
        last=m[("BTC","4h")]
        self.assertEqual(identify(m,cutoff)["mode"],REVERSAL,identify(m,cutoff))
        self.assertTrue(identify(m,cutoff)["prior_8_bars_include_bear"])
        only_first=m.copy();only_first[("BTC","4h")]=last[:-1]
        early=identify(only_first,last[-2]["t"]+F)
        self.assertIsNone(early["mode"])

    def test_bearish_market_cannot_renew_any_long(self):
        c,m,cutoff=fixture("bear")
        self.assertEqual(promote(c,m)[0],None)
        self.assertIsNone(identify(m,cutoff)["mode"])

    def test_stale_and_gapped_btc_fail_closed(self):
        c,m,cutoff=fixture("up")
        self.assertEqual(identify(m,cutoff+F)["status"],"UNVERIFIED")
        broken=m.copy()
        missing=list(m[("BTC","4h")])
        missing[-2]={**missing[-2],"t":missing[-2]["t"]+Q}
        broken[("BTC","4h")]=missing
        self.assertEqual(identify(broken,cutoff)["status"],"UNVERIFIED")
        self.assertIsNone(promote(c,{("BTC","4h"):m[("BTC","4h")]})[0])

    def test_future_btc_does_not_change_previous_regime(self):
        c,m,cutoff=fixture("up")
        original=identify(m,cutoff)
        m[("BTC","4h")].append({"t":m[("BTC","4h")][-1]["t"]+F,
                                 "o":10.,"h":10.,"l":5.,"c":5.,"v":1000.})
        self.assertEqual(original,identify(m,cutoff))

    def test_separate_groups_no_double_count_and_future_entry_only(self):
        c,m,cutoff=fixture("up")
        got,audit=promote_all([c],m)
        self.assertEqual(audit["uptrend_setups"],1)
        self.assertEqual(audit["reversal_setups"],0)
        self.assertEqual(len(got),1)
        j={"trades":[]}
        self.assertTrue(register(j,{**got[0],"registered_at_ms":cutoff+20_000}))
        self.assertFalse(register(j,{**got[0],"registered_at_ms":cutoff+20_000}))
        self.assertEqual(j["trades"][0]["status"],"pending")
        self.assertEqual(j["trades"][0]["entry_policy"],"OBSERVED_NEXT_FUTURE_OPEN")
        self.assertEqual(j["trades"][0]["bull_long_version"],VERSION)
        self.assertFalse(j["trades"][0]["live_allowed"])
        advance(j,m)
        self.assertEqual(j["trades"][0]["status"],"pending")
        self.assertEqual(report({})["modes"][UPTREND][got[0]["strategy"]]["closed"],0)
