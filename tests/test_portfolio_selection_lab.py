"""First-observation, no-lookahead parallel PAPER selection lab."""
import copy
import unittest
from portfolio_selection_lab import update,ARMS,STATE_KEY,VERSION
from decision_council import VERSION as COUNCIL_VERSION

T=1_800_000_000_000


def sample(idx,strategy="EMA_PULLBACK_SHORT_1H",symbol=None,quality=4,
           v2="PASS_SHADOW",book=True,strict=True,council="PAPER_PASS"):
    sym=symbol or ["BTC","ETH","SOL","XRP","DOGE"][idx-1]
    ident=f"{sym}:1h:{strategy}:{T+idx*3_600_000}"
    trade={"id":ident,"source":"BingX","strategy":strategy,"symbol":sym,
           "side":"SHORT","signal_open_ms":T+idx*3_600_000,
           "registered_at_ms":T+10_000,"earliest_entry_ms":T+3_600_000,
           "entry_policy":"OBSERVED_NEXT_FUTURE_OPEN",
           "status":"pending","entry_ms":None,"net_r":None}
    screen={"id":ident,"source":"BingX","symbol":sym,"strategy":strategy,
            "screen_observed_ms":T+20_000,"quality_checks_passed":quality,
            "execution":("CURRENT_SNAPSHOT_PASS_NOT_EXECUTION_PROOF" if book
                         else "NO_SYNCHRONIZED_BOOK_EVIDENCE"),
            "entry_v2_shadow":{"status":v2,"rule_version":"V2_FROZEN_PIT"},
            "six_role_council":{"version":COUNCIL_VERSION,"status":council,
                "skeptic":{"three_independent_objections":[
                     {"check":"LIQUIDITY_AND_FILL",
                      "finding":"PUBLIC_SNAPSHOT_ACCEPTABLE_NOT_FILL_PROOF"
                                if strict else "BLOCK_HIGH_SWEEP_COST"}]}}}
    return trade,screen


class SelectionLabTests(unittest.TestCase):
    def test_all_arms_created_without_any_raw_journal_edits(self):
        p,s=sample(1)
        original=copy.deepcopy(p)
        state={}
        report=update(state,{"trades":[p]},[s],T+100_000)
        self.assertEqual(set(report["arms"]),set(ARMS))
        self.assertEqual(p,original)
        for name in ARMS:
            self.assertEqual(report["arms"][name]["selected"],1)
            self.assertEqual(report["arms"][name]["active_reserved_risk_pct"],1)
        self.assertFalse(report["live_orders_enabled"])
        self.assertEqual(update(state,{"trades":[p]},[s],T+200_000)["arms"]
                         ["FIRST_SEEN"]["selected"],1)

    def test_book_mismatch_rejects_only_book_arms_and_council_condition(self):
        p,s=sample(1,book=False,strict=False,council="PAPER_REVIEW")
        out=update({},{"trades":[p]},[s],T+100_000)
        for name in ("FIRST_SEEN","V2_ONLY","QUALITY_4"):
            self.assertEqual(out["arms"][name]["selected"],1)
        for name in ("V2_BOOK_SCREEN","V2_BOOK_STRICT","COUNCIL_V3"):
            self.assertEqual(out["arms"][name]["selected"],0)
        self.assertEqual(out["arms"]["V2_BOOK_SCREEN"]["rejected_closed"],0)

    def test_strict_sweep_rejects_book_screen_pass(self):
        p,s=sample(1,book=True,strict=False)
        out=update({},{"trades":[p]},[s],T+100_000)
        self.assertEqual(out["arms"]["V2_BOOK_SCREEN"]["selected"],1)
        self.assertEqual(out["arms"]["V2_BOOK_STRICT"]["selected"],0)

    def test_two_risk_slots_and_same_symbol(self):
        raws=[]; screens=[]
        for i in (1,2,3):
            p,s=sample(i)
            raws.append(p);screens.append(s)
        report=update({},{"trades":raws},screens,T+100_000)
        for name in ARMS:
            self.assertEqual(report["arms"][name]["selected"],2)
            self.assertEqual(report["arms"][name]["active_reserved_risk_pct"],2)
            self.assertEqual(report["arms"][name]["decisions_by_reason"]
                             ["BLOCK_TOTAL_2PCT_CAP"],1)
        p,s=sample(4,symbol="BTC")
        state={}
        p0,s0=sample(1)
        r=update(state,{"trades":[p0,p]},[s0,s],T+100_000)
        self.assertEqual(r["arms"]["FIRST_SEEN"]["decisions_by_reason"]
                         ["BLOCK_SAME_SYMBOL"],1)

    def test_missed_winner_and_settlement_keep_first_decision(self):
        a,sa=sample(1);b,sb=sample(2);c,sc=sample(3)
        state={}
        update(state,{"trades":[a,b,c]},[sa,sb,sc],T+100_000)
        a.update(status="closed",entry_ms=T+3_600_000,
                 net_r=-1.1,exit_ms=T+7_200_000)
        c.update(status="closed",entry_ms=T+3_600_000,
                 net_r=2.2,exit_ms=T+7_200_000)
        out=update(state,{"trades":[a,b,c]},[],T+7_300_000)
        v=out["arms"]["FIRST_SEEN"]
        self.assertEqual(v["closed"],1)
        self.assertEqual(v["fixed_reference_pct_net_model"],-1.1)
        self.assertEqual(v["rejected_but_won"],1)
        self.assertEqual(v["rejected_net_r_opportunity_cost"],2.2)

    def test_no_backfill_for_late_or_unregistered_screen(self):
        a,sa=sample(1)
        sa["screen_observed_ms"]=a["earliest_entry_ms"]
        a["status"]="closed"
        out=update({},{"trades":[a]},[sa],T+5_000_000)
        self.assertEqual(out["first_observation_candidates_eligible_this_scan"],0)
        self.assertEqual(out["arms"]["FIRST_SEEN"]["screened"],0)

    def test_old_v2_selection_shadow_not_fabricated_as_v3(self):
        a,sa=sample(1,council="PAPER_PASS")
        sa["six_role_council"]["version"]="SIX_ROLE_PAPER_COUNCIL_V2_RISK_3_4_FROZEN"
        r=update({},{"trades":[a]},[sa],T+100_000)
        self.assertEqual(r["arms"]["COUNCIL_V3"]["selected"],0)
        self.assertEqual(r["arms"]["V2_ONLY"]["selected"],1)
