"""Six-role PAPER council: source chronology, veto, and immutable comparison."""
import unittest
from decision_council import evaluate, VERSION
from paper_journal import register
from signal_selector import screen as selection_screen
from signal_cohort_eval import evaluate as eval_cohorts
from vwap_trend_modes import VWAP_SHORT, VWAP_LONG

STEP=900000
F=4*3600000
BASE=1800000000000
BASE-=BASE%F


def bar(t,c=100.,v=100.):
    return dict(t=t,o=c+0.2,h=c+0.8,l=c-0.8,c=c,v=v)


def fixture(name=VWAP_SHORT,side="SHORT",btc_bear=True):
    t=BASE+40*F
    signal=[bar(t-(99-i)*STEP,100.,100.) for i in range(100)]
    signal[-1]["v"]=165.
    signal[-1].update(o=100.4,h=101.,l=99.,c=100.)
    btc=[bar(t-60*F+i*F,150-i*.3 if btc_bear else 90+i*.3)
         for i in range(61)]
    ref=100.;stop=102.;take=96.
    if side=="LONG":stop=98.;take=104.
    c={"symbol":"ETH","source":"BingX","frame":"15m","side":side,
       "strategy":name,"signal_open_ms":t,"reference_close":ref,
       "stop":stop,"take":take}
    market={("ETH","15m"):signal,("BTC","4h"):btc}
    observed=t+STEP+60_000
    book={"status":"OK","observed_ms":observed-10_000,
          "spread_bps":4.,"bid_depth_within_0_5pct_usdt":4000.,
          "ask_depth_within_0_5pct_usdt":3000.,
          "buy_sweep_cost_bps":4.,"sell_sweep_cost_bps":4.}
    journal={"trades":[]}
    assert register(journal,dict(c,registered_at_ms=observed-1000))
    return c,market,book,journal,observed


class CouncilTests(unittest.TestCase):
    def test_six_roles_and_pass_for_short_in_bear_market(self):
        c,m,b,j,t=fixture()
        out=evaluate(c,m,b,j,t)
        self.assertEqual(out["status"],"PAPER_PASS",out)
        self.assertEqual(out["version"],VERSION)
        self.assertEqual(out["analyst"]["btc_4h"]["direction"],"BEAR")
        self.assertEqual(len(out["skeptic"]["three_independent_objections"]),3)
        self.assertFalse(out["news"]["news_verified"])
        self.assertFalse(out["executor_logger"]["real_order_submitted"])
        self.assertFalse(out["live_allowed"])
        self.assertEqual(out["risk_manager"]["budget_pct"],2.0)
        self.assertEqual(out["risk_manager"]["risk_tier"],"ENHANCED_2PCT_PAPER")
        self.assertEqual(out["risk_manager"]["risk_budget_usdt"],7.3)
        self.assertEqual(j["trades"][0]["status"],"pending")

    def test_normal_risk_tier_1_percent_when_quality_not_exceptional(self):
        c,m,b,j,t=fixture()
        m[("ETH","15m")][-1]["v"]=125.  # Valid, but below 1.5x enhanced gate.
        r=evaluate(c,m,b,j,t)
        self.assertEqual(r["status"],"PAPER_PASS")
        self.assertEqual(r["risk_manager"]["budget_pct"],1.0)
        self.assertEqual(r["risk_manager"]["risk_budget_usdt"],3.65)
        self.assertFalse(r["risk_manager"]["enhanced_tier_conditions_met"])

    def test_no_2_percent_when_other_pending_paper_same_coin(self):
        c,m,b,j,t=fixture()
        j["trades"].append(dict(id="other",symbol="ETH",side="SHORT",
                                status="pending"))
        r=evaluate(c,m,b,j,t)
        self.assertEqual(r["risk_manager"]["budget_pct"],1.0)
        self.assertEqual(r["risk_manager"]["active_virtual_same_symbol_side_overlap"],1)

    def test_veto_or_unverified_cannot_get_2_percent(self):
        c,m,b,j,t=fixture(btc_bear=False)
        r=evaluate(c,m,b,j,t)
        self.assertEqual(r["status"],"PAPER_BLOCK")
        self.assertEqual(r["risk_manager"]["budget_pct"],1.0)
        c,m,b,j,t=fixture()
        r=evaluate(c,m,None,j,t)
        self.assertEqual(r["status"],"PAPER_REVIEW")
        self.assertEqual(r["risk_manager"]["budget_pct"],1.0)

    def test_2_percent_tier_never_modifies_raw_paper_trade(self):
        c,m,b,j,t=fixture()
        original=dict(j["trades"][0])
        r=evaluate(c,m,b,j,t)
        self.assertEqual(r["risk_manager"]["budget_pct"],2.0)
        self.assertEqual(original,j["trades"][0])
        self.assertFalse(r["risk_manager"]["live_risk_approved"])

    def test_frozen_vwap_opposite_trend_is_blocked(self):
        c,m,b,j,t=fixture(btc_bear=False)
        r=evaluate(c,m,b,j,t)
        self.assertEqual(r["status"],"PAPER_BLOCK")
        self.assertIn("FROZEN_VWAP_DIRECTION_OPPOSES_TREND",r["hard_veto_reasons"])

    def test_missing_book_is_review_not_evidence_of_liquidity(self):
        c,m,b,j,t=fixture()
        r=evaluate(c,m,None,j,t)
        self.assertEqual(r["status"],"PAPER_REVIEW")
        self.assertIn("UNVERIFIED_NO_SYNCHRONIZED_BOOK",r["unverified_reasons"])

    def test_bad_risk_or_wide_book_vetoes(self):
        c,m,b,j,t=fixture()
        c["stop"]=108.
        self.assertEqual(evaluate(c,m,b,j,t)["status"],"PAPER_BLOCK")
        c,m,b,j,t=fixture()
        b["spread_bps"]=45.
        out=evaluate(c,m,b,j,t)
        self.assertEqual(out["status"],"PAPER_BLOCK")
        self.assertIn("BLOCK_WIDE_SPREAD",out["hard_veto_reasons"])

    def test_no_future_btc_or_signal_bars_affect_past_verdict(self):
        c,m,b,j,t=fixture()
        base=evaluate(c,m,b,j,t)
        m[("BTC","4h")].append(bar(c["signal_open_ms"]+F,1.))
        m[("ETH","15m")].append(bar(c["signal_open_ms"]+STEP,10000.,9999.))
        self.assertEqual(base,evaluate(c,m,b,j,t))

    def test_late_observation_cannot_claim_pass(self):
        c,m,b,j,t=fixture()
        out=evaluate(c,m,b,j,t+STEP)
        self.assertNotEqual(out["status"],"PAPER_PASS")
        self.assertIn("OBSERVATION_NOT_IN_VALID_POST_CLOSE_WINDOW",
                      out["unverified_reasons"])

    def test_no_verified_news_no_assertion_of_no_news(self):
        c,m,b,j,t=fixture()
        r=evaluate(c,m,b,j,t)
        self.assertFalse(r["news"]["checked_public_announcements"])
        self.assertFalse(r["news"]["veto_supported"])
        self.assertIn("Unknown news",r["news"]["note"])

    def test_screen_attaches_first_observation_six_role_label(self):
        c,m,b,j,t=fixture()
        result=selection_screen([c],m,{"ETH":b},j,t)
        self.assertEqual(result["six_role_council_counts"]["PAPER_PASS"],1)
        self.assertEqual(result["all"][0]["six_role_council"]["status"],"PAPER_PASS")

    def test_cohort_council_does_not_backfill_and_excludes_postentry(self):
        c,m,b,j,t=fixture()
        screened=selection_screen([c],m,{"ETH":b},j,t)
        row=screened["all"][0]
        original=dict(j["trades"][0],status="closed",net_r=1.1,
                      entry_ms=t+2*STEP,exit_ms=t+3*STEP)
        other=dict(original,id="OTHER",net_r=-9.)
        history={"records":[row,{"id":"OTHER","screen_observed_ms":t,
                    "six_role_council":{"version":"OLD","status":"PAPER_PASS"}}]}
        result=eval_cohorts(history,{"trades":[original,other]})
        council=result["six_role_council_comparison"]
        self.assertEqual(council["by_decision"]["PAPER_PASS"]["closed"],1)
        self.assertEqual(council["by_decision"]["PAPER_PASS"]["net_r"],1.1)
        self.assertEqual(council["historical_unlabeled_excluded"],1)
        row["six_role_council"]["status"]="PAPER_BLOCK"
        # First frozen record wins; re-ratings cannot change it.
        history["records"].insert(1,dict(row,six_role_council={
            "version":VERSION,"status":"PAPER_PASS"}))
        self.assertEqual(eval_cohorts(history,{"trades":[original]})
            ["six_role_council_comparison"]["by_decision"]["PAPER_BLOCK"]["closed"],1)

    def test_late_screen_or_legacy_never_enters_council_stat(self):
        c,m,b,j,t=fixture()
        row=selection_screen([c],m,{"ETH":b},j,t)["all"][0]
        trade=dict(j["trades"][0],status="closed",net_r=8.,
                   entry_ms=t,exit_ms=t+3*STEP)
        report=eval_cohorts({"records":[row]},{"trades":[trade]})
        self.assertEqual(report["six_role_council_comparison"]
                         ["by_decision"]["PAPER_PASS"]["closed"],0)
