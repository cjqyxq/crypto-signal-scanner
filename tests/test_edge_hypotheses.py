"""All five execution hypotheses are independent, point-in-time and PAPER only."""
import copy
import unittest
from edge_hypotheses import (
    update, gate, observations, corr_btc_asof,
    active_retest_symbols, STATE_KEY, ARMS, VERSION, STEPS,
)

H=3_600_000
T=1_800_000_000_000  # aligned completed 1h candle open


def candle(t,price=103.,o=None,h=None,l=None,c=None,v=100.):
    return {"t":t,"o":price if o is None else o,
            "h":price+1 if h is None else h,
            "l":price-1 if l is None else l,
            "c":price if c is None else c,"v":v}


def fixture(symbol="ALT",delay_ms=30_000):
    raw={"id":f"{symbol}:1h:EMA_PULLBACK_SHORT_1H:{T}",
         "symbol":symbol,"frame":"1h","strategy":"EMA_PULLBACK_SHORT_1H",
         "side":"SHORT","source":"BingX",
         "signal_open_ms":T,"reference_close":100.,
         "stop":106.,"take":95.,
         "registered_at_ms":T+H+5_000,
         "earliest_entry_ms":T+2*H,
         "entry_policy":"OBSERVED_NEXT_FUTURE_OPEN",
         "entry_ms":None,"status":"pending",
         "slippage_each_side":.0005}
    screen={"id":raw["id"],"source":"BingX","symbol":symbol,
            "strategy":raw["strategy"],"frame":"1h","side":"SHORT",
            "screen_observed_ms":T+H+delay_ms}
    rows=[candle(T-(49-i)*H,
                 price=103+(.2 if i%5==0 else -.2 if i%4==0 else 0))
          for i in range(49)]
    rows.append(candle(T,o=102.2,h=103.0,l=99.,c=100.))
    btc=[candle(z["t"],price=z["c"]*300) for z in rows]
    book={symbol:{"symbol":symbol,"status":"OK",
                  "observed_ms":screen["screen_observed_ms"]-1000,
                  "spread_bps":3.,"buy_sweep_cost_bps":2.,
                  "sell_sweep_cost_bps":2.}}
    market={(symbol,"1h"):rows,("BTC","1h"):btc}
    return raw,screen,market,book


class ShadowHypothesesTests(unittest.TestCase):
    def test_all_arms_register_only_first_observation_no_raw_mutation(self):
        raw,screen,market,books=fixture()
        self.assertEqual(gate("COST_25PCT_R",observations(
            raw,screen,market,books)),"PASS")
        original=copy.deepcopy(raw)
        state={}
        report=update(state,{"trades":[raw]},[screen],market,books,
                      screen["screen_observed_ms"])
        self.assertEqual(set(report["arms"]),set(ARMS))
        self.assertEqual(raw,original)
        self.assertEqual(report["new_eligible_source_observations"],1)
        self.assertTrue(report["no_real_orders"])
        self.assertTrue(report["no_live_promotions"])
        self.assertEqual(report["arms"]["UNFILTERED_2SLOT"]["selected"],1)
        self.assertEqual(report["arms"]["RETEST_EMA20"]["selected"],1)
        self.assertEqual(report["arms"]["CORRELATION_ONE_CLUSTER"]["selected"],1)
        self.assertEqual(active_retest_symbols(state),{"ALT"})
        same=update(state,{"trades":[raw]},[screen],market,books,
                    screen["screen_observed_ms"])
        self.assertEqual(same["arms"]["UNFILTERED_2SLOT"]["screened"],1)
        self.assertEqual(state[STATE_KEY]["version"],VERSION)

    def test_cost_unknown_and_high_costs_block(self):
        raw,screen,market,books=fixture()
        unknown=observations(raw,screen,market,{})
        self.assertEqual(gate("COST_25PCT_R",unknown),"UNVERIFIED_BOOK_COST")
        poor=copy.deepcopy(books)
        poor["ALT"]["spread_bps"]=80.
        bad=observations(raw,screen,market,poor)
        self.assertEqual(gate("COST_25PCT_R",bad),
                         "BLOCK_EXPENSIVE_EXECUTION")
        rep=update({},{"trades":[raw]},[screen],market,{},screen["screen_observed_ms"])
        self.assertEqual(rep["arms"]["COST_25PCT_R"]["selected"],0)
        self.assertEqual(rep["arms"]["UNFILTERED_2SLOT"]["selected"],1)

    def test_mismatched_source_or_legacy_registrations_fail_closed(self):
        raw,screen,market,books=fixture()
        wrong=copy.deepcopy(screen)
        wrong["symbol"]="ANOTHER"
        r=update({},{"trades":[raw]},[wrong],market,books,
                 screen["screen_observed_ms"])
        self.assertEqual(r["new_eligible_source_observations"],0)
        raw["entry_policy"]="LEGACY_NEXT_OPEN_UNOBSERVED"
        r=update({},{"trades":[raw]},[screen],market,books,
                 screen["screen_observed_ms"])
        self.assertEqual(r["new_eligible_source_observations"],0)

    def test_model_book_cost_does_not_double_count_half_spread(self):
        raw,screen,market,books=fixture()
        feature=observations(raw,screen,market,books)
        # 5bps fees each side + max(5bps modeled slippage per side,
        # 2+2bps book sweep) = 20bps total.
        self.assertEqual(feature["estimated_roundtrip_cost_bps"],20.)
        self.assertAlmostEqual(feature["estimated_cost_to_stop_ratio"],.03333,
                               places=5)
        books["ALT"]["sell_sweep_cost_bps"]=30.
        feature=observations(raw,screen,market,books)
        self.assertEqual(feature["estimated_roundtrip_cost_bps"],42.)
        self.assertEqual(gate("COST_25PCT_R",feature),
                         "BLOCK_EXPENSIVE_EXECUTION")

    def test_fast_screen_rejects_delay_without_lookahead_selection(self):
        raw,screen,market,books=fixture(delay_ms=15*60_000)
        rep=update({},{"trades":[raw]},[screen],market,books,
                   screen["screen_observed_ms"])
        self.assertEqual(rep["arms"]["FAST_10MIN"]["selected"],0)
        self.assertEqual(rep["arms"]["FAST_10MIN"]["decision_reasons"],
                         {"BLOCK_LATE_SCREEN_OVER_10MIN":1})
        self.assertEqual(rep["arms"]["UNFILTERED_2SLOT"]["selected"],1)

    def test_crash_chasing_fail_closed(self):
        raw,screen,market,books=fixture()
        features=observations(raw,screen,market,books)
        self.assertEqual(gate("CRASH_REBREAK",features),"PASS")
        features["24h_change_pct_at_signal"]=-18.
        features["recent_rebound_1pct_and_rebreak"]=False
        self.assertEqual(gate("CRASH_REBREAK",features),
                         "BLOCK_POST_CRASH_CHASE")
        features["recent_rebound_1pct_and_rebreak"]=True
        self.assertEqual(gate("CRASH_REBREAK",features),"PASS")
        features["24h_change_pct_at_signal"]=None
        self.assertEqual(gate("CRASH_REBREAK",features),
                         "UNVERIFIED_CLOSED_24H")

    def test_correlated_second_coin_rejected_under_cluster_1pct(self):
        a,sa,ma,ba=fixture("ALT")
        b,sb,mb,bb=fixture("ALT2")
        state={}
        market={**ma,**{k:v for k,v in mb.items() if k!=("BTC","1h")}}
        books={**ba,**bb}
        rep=update(state,{"trades":[a,b]},[sa,sb],market,books,
                   sa["screen_observed_ms"])
        corr=rep["arms"]["CORRELATION_ONE_CLUSTER"]
        self.assertEqual(corr["selected"],1)
        self.assertEqual(corr["decision_reasons"]["BLOCK_CORRELATED_1PCT_CLUSTER"],1)
        self.assertEqual(rep["arms"]["UNFILTERED_2SLOT"]["selected"],2)
        self.assertEqual(corr["reserved_paper_stop_risk_pct"],1)

    def test_retest_after_completed_confirmation_then_next_open_only(self):
        raw,screen,market,books=fixture()
        state={}
        update(state,{"trades":[raw]},[screen],market,books,
               screen["screen_observed_ms"])
        events=state[STATE_KEY]["arms"]["RETEST_EMA20"]
        e=events[0]
        level=e["retest_level"]
        self.assertGreater(level,100.)
        self.assertLess(level,106.)
        # Complete the *already-open* bar: cannot use the pre-registration
        # wick to retrospectively confirm a retest.
        market[("ALT","1h")].append(
            candle(T+H,o=100.,h=level+.4,l=99.,c=level-.2))
        update(state,{"trades":[raw]},[],market,books,T+2*H)
        self.assertEqual(e["retest_status"],"WAIT_RETEST")
        self.assertIsNone(e["retest_entry"])
        # Future confirmed retest: bar close below EMA20, no stop/TP touch.
        market[("ALT","1h")].append(
            candle(T+2*H,o=101.,h=level+.1,l=98.,c=level-.15))
        update(state,{"trades":[raw]},[],market,books,T+3*H)
        self.assertEqual(e["retest_status"],"WAIT_ENTRY")
        self.assertIsNone(e["retest_entry"])
        # Entry allowed only at NEXT bar OPEN.
        market[("ALT","1h")].append(
            candle(T+3*H,o=101.,h=102.,l=98.,c=100.))
        update(state,{"trades":[raw]},[],market,books,T+4*H)
        self.assertEqual(e["retest_status"],"OPEN")
        self.assertEqual(e["retest_entry_ms"],T+3*H)
        self.assertAlmostEqual(e["retest_entry"],100.9495,places=5)
        market[("ALT","1h")].append(
            candle(T+4*H,o=99.,h=100.,l=94.,c=95.))
        result=update(state,{"trades":[raw]},[],market,books,T+5*H)
        self.assertEqual(e["retest_status"],"CLOSED")
        self.assertEqual(e["reason"],"TAKE")
        self.assertEqual(result["arms"]["RETEST_EMA20"]["closed"],1)
        self.assertGreater(e["retest_net_r"],0)
        self.assertEqual(active_retest_symbols(state),set())
        # Raw journal stays untouched as independent benchmark.
        self.assertEqual(raw["status"],"pending")
        self.assertIsNone(raw["entry_ms"])

    def test_retest_both_stop_target_same_bar_counts_stop_first(self):
        raw,screen,market,books=fixture()
        state={}
        update(state,{"trades":[raw]},[screen],market,books,
               screen["screen_observed_ms"])
        e=state[STATE_KEY]["arms"]["RETEST_EMA20"][0]
        market[("ALT","1h")].append(
            candle(T+H,o=100.,h=101.,l=99.,c=100.))
        market[("ALT","1h")].append(
            candle(T+2*H,o=101.,h=e["retest_level"]+.1,
                   l=98.,c=e["retest_level"]-.1))
        update(state,{"trades":[raw]},[],market,books,T+3*H)
        self.assertEqual(e["retest_status"],"WAIT_ENTRY")
        market[("ALT","1h")].append(
            candle(T+3*H,o=101.,h=107.,l=94.,c=99.))
        update(state,{"trades":[raw]},[],market,books,T+4*H)
        self.assertEqual(e["reason"],"BOTH_STOP_FIRST")
        self.assertLess(e["retest_net_r"],-1)

    def test_no_after_entry_backfill_or_unverified_missing_symbol(self):
        raw,screen,market,books=fixture()
        raw.update(status="closed",entry_ms=T+H,net_r=50.)
        rep=update({},{"trades":[raw]},[screen],market,books,
                   screen["screen_observed_ms"])
        self.assertEqual(rep["new_eligible_source_observations"],0)
        self.assertEqual(rep["arms"]["UNFILTERED_2SLOT"]["closed"],0)
        self.assertEqual(rep["arms"]["RETEST_EMA20"]["closed"],0)


if __name__=="__main__":
    unittest.main()
