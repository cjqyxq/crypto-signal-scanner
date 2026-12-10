"""Forward-only BingX derivatives SMART MONEY RADAR tests."""
import unittest
from smart_money_radar import (parse_premium_index, record_funding, evaluate,
    candidates, technical_label, VERSION, SHORT, LONG, STEP, HOUR, CORE, NO_CHAIN)
from paper_journal import HOLDS, register

BASE = 1_800_000_000_000
BASE -= BASE % STEP


def bars(count=120, trend=-1):
    result = []
    for i in range(count):
        close = 100 + trend*0.035*i
        result.append({"t":BASE+i*STEP, "o":close+0.02,
                       "h":close+0.2, "l":close-0.2, "c":close,
                       "v":100 if i<count-1 else 160})
    return result


def market_state(side="SHORT"):
    sign = -1 if side == "SHORT" else 1
    rows = bars(120, sign)
    # Make the price threshold unambiguous.
    for i in range(115,120):
        close = 100 + sign*(i-115)*0.40
        rows[i].update(c=close, o=close+.02, h=close+.2, l=close-.2)
    cutoff = rows[-1]["t"]+STEP
    state = {"oi_history":{"BTC":[
       {"source":"BingX","observed_ms":cutoff-45*60000,
        "exchange_ms":cutoff-45*60000-1000,"open_interest_base":100.},
       {"source":"BingX","observed_ms":cutoff-5*60000,
        "exchange_ms":cutoff-5*60000-1000,"open_interest_base":103.}]},
       "smr_funding_history":{"BTC":[{
        "source":"BingX", "observed_ms":cutoff-5*60000,
        "exchange_update_ms":cutoff-5*60000-1000,
        "last_funding_rate":.0003 if side=="SHORT" else -.0003}]}}
    return {("BTC","15m"):rows},state,cutoff


class RadarTests(unittest.TestCase):
    def test_parse_uses_actual_bingx_field_names(self):
        now=BASE+3*HOUR
        doc={"code":0,"data":[
            {"symbol":"BTC-USDT","markPrice":"100","indexPrice":"100.1",
             "lastFundingRate":"0.00030","updateTime":now-1000},
            {"symbol":"DOGE-USDT","markPrice":"3","indexPrice":"3",
             "lastFundingRate":"nan","updateTime":now-1000},
            {"symbol":"BTCUSDT","markPrice":"100","indexPrice":"100",
             "lastFundingRate":"0.3","updateTime":now-1000}]}
        d=parse_premium_index(doc,now)
        self.assertEqual(set(d),{"BTC"})
        self.assertEqual(d["BTC"]["observed_ms"],now)
        self.assertEqual(d["BTC"]["last_funding_rate"],.0003)

    def test_last_settled_rate_can_be_8h_old_but_not_13h(self):
        now=BASE+12*HOUR
        doc={"code":0,"data":[{"symbol":"BTC-USDT",
             "markPrice":"100","indexPrice":"100",
             "lastFundingRate":"0.0003","updateTime":now-8*HOUR}]}
        self.assertEqual(set(parse_premium_index(doc,now)),{"BTC"})
        doc["data"][0]["updateTime"]=now-13*HOUR
        self.assertEqual(parse_premium_index(doc,now),{})

    def test_funding_samples_monotone_and_bounded(self):
        now=BASE+3*HOUR
        state={}
        doc={"code":0,"data":{"symbol":"BTC-USDT","markPrice":"100",
            "indexPrice":"100", "lastFundingRate":".0004",
            "updateTime":now-1000}}
        parsed=parse_premium_index(doc,now)
        self.assertEqual(record_funding(state,parsed,now),1)
        self.assertEqual(record_funding(state,parsed,now),0)

    def test_short_and_long_signals_only_on_closed_history(self):
        for side,name in (("SHORT",SHORT),("LONG",LONG)):
            market,state,cutoff=market_state(side)
            label=evaluate("BTC",market,state,cutoff)
            self.assertEqual(label["status"],"DERIV_ANOMALY", label)
            self.assertEqual(label["side"],side)
            self.assertEqual(label["onchain_status"], NO_CHAIN)
            self.assertFalse(label["live_allowed"])
            setups,diag=candidates("BTC",market,state)
            self.assertEqual(len(setups),1)
            self.assertEqual(setups[0]["strategy"],name)
            self.assertEqual(diag[name],"CANDIDATE")
            self.assertIn(name,HOLDS)

    def test_future_oi_or_funding_never_backfills_an_old_signal(self):
        market,state,cutoff=market_state()
        baseline=evaluate("BTC",market,state,cutoff)
        state["oi_history"]["BTC"].append({
          "source":"BingX","observed_ms":cutoff+60_000,
          "exchange_ms":cutoff+59_000,"open_interest_base":10000.})
        state["smr_funding_history"]["BTC"].append({
          "source":"BingX","observed_ms":cutoff+60_000,
          "exchange_update_ms":cutoff+59_000,
          "last_funding_rate":-.02})
        self.assertEqual(baseline,evaluate("BTC",market,state,cutoff))
        self.assertEqual(evaluate("BTC",market,state,cutoff-STEP)["status"],
                         "UNVERIFIED")

    def test_stale_or_missing_data_fails_closed(self):
        market,state,cutoff=market_state()
        state["oi_history"]={}
        self.assertEqual(evaluate("BTC",market,state,cutoff)["status"],"UNVERIFIED")
        self.assertEqual(candidates("BTC",market,state)[0],[])
        market,state,cutoff=market_state()
        state["smr_funding_history"]={}
        self.assertEqual(evaluate("BTC",market,state,cutoff)["status"],"UNVERIFIED")

    def test_vwap_and_smc_shadow_label_is_asof_cutoff(self):
        market,state,cutoff=market_state()
        candidate={"strategy":"ROLLING_VWAP_REV_SHORT_15M","symbol":"BTC",
            "frame":"15m","side":"SHORT","source":"BingX",
            "signal_open_ms":cutoff-STEP}
        label=technical_label(candidate,market,state)
        self.assertEqual(label["status"],"DERIV_PLUS_VWAP_SMC")
        self.assertFalse(label["three_source_confluence"])
        candidate["side"]="LONG"
        self.assertEqual(technical_label(candidate,market,state)["status"],
                         "OPPOSITE_DERIV_DIRECTION")
        candidate["strategy"]="SMC_BOS_FVG_SHORT_15M"
        self.assertEqual(technical_label(candidate,market,state)["status"],
                         "OPPOSITE_DERIV_DIRECTION")

    def test_prospective_paper_entry_never_live(self):
        market,state,cutoff=market_state()
        setups,_=candidates("BTC",market,state)
        z=dict(setups[0],registered_at_ms=cutoff+30_000)
        j={"trades":[]}
        self.assertTrue(register(j,z))
        self.assertEqual(j["trades"][0]["status"],"pending")
        self.assertEqual(j["trades"][0]["earliest_entry_ms"],cutoff+STEP)
        self.assertFalse(register(j,z))

    def test_reject_unverified_onchain_without_provider(self):
        market,state,cutoff=market_state()
        status=evaluate("BTC",market,state,cutoff)
        self.assertFalse(status["onchain_confirmed"])
        self.assertNotIn("insider",str(status).lower())
