"""Forward-only PAPER portfolio: 1% per trade, 2% total, no orders."""
import copy
import unittest
from portfolio_pilot import update,STATE_KEY,VERSION
from decision_council import VERSION as COUNCIL_VERSION

def pair(idx,model="EMA_PULLBACK_SHORT_1H",symbol=None,tier="BASE_1PCT_PAPER",
         approved=True):
    sym=symbol or ("BTC" if idx==1 else "ETH" if idx==2 else "SOL")
    ident=f"{sym}:1h:{model}:{1800000000000+idx*3600000}"
    raw={"id":ident,"source":"BingX","strategy":model,"symbol":sym,
         "side":"SHORT","signal_open_ms":1800000000000+idx*3600000,
         "registered_at_ms":1800000001000,"earliest_entry_ms":1800003600000,
         "entry_ms":None,"status":"pending","net_r":None}
    screen={"id":ident,"strategy":model,"symbol":sym,
            "screen_observed_ms":1800000002000,
            "quality_checks_passed":4,"six_role_council":{
                "version":COUNCIL_VERSION,
                "status":"PAPER_PASS" if approved else "PAPER_BLOCK",
                "risk_manager":{"risk_tier":tier}}}
    return raw,screen


class PaperPortfolioTests(unittest.TestCase):
    def test_never_more_than_2pct_reserved_or_two_normal_positions(self):
        raws=[]; screens=[]
        for i in (1,2,3):
            r,s=pair(i);raws.append(r);screens.append(s)
        orig=copy.deepcopy(raws)
        state={}
        out=update(state,{"trades":raws},screens,1800000003000)
        self.assertEqual(out["active_reserved_stop_risk_pct"],2.)
        self.assertEqual(out["active_model_positions"],2)
        self.assertEqual(out["total_selected"],2)
        self.assertEqual(out["new_rejected_by_reason"]
                         ["TOTAL_2PCT_STOP_BUDGET_EXHAUSTED"],1)
        self.assertEqual(raws,orig)
        self.assertFalse(out["live_orders_enabled"])
        again=update(state,{"trades":raws},screens,1800000004000)
        self.assertEqual(again["new_selected"],[])
        self.assertEqual(again["total_selected"],2)

    def test_2pct_enhanced_uses_whole_budget(self):
        a,sa=pair(1,tier="ENHANCED_2PCT_PAPER")
        b,sb=pair(2)
        s={}
        out=update(s,{"trades":[a,b]},[sa,sb],1800000003000)
        self.assertEqual(out["total_selected"],1)
        self.assertEqual(out["active_reserved_stop_risk_pct"],2.)
        self.assertEqual(out["new_selected"][0]["risk_pct"],2.)

    def test_symbol_overlap_disallowed_even_for_different_models(self):
        a,sa=pair(1)
        b,sb=pair(2,model="ROLLING_VWAP_REV_SHORT_15M",symbol="BTC")
        out=update({},{"trades":[a,b]},[sa,sb],1800000003000)
        self.assertEqual(out["total_selected"],1)
        self.assertEqual(out["new_rejected_by_reason"]
                         ["SAME_SYMBOL_ALREADY_RESERVED"],1)

    def test_old_label_block_and_after_entry_cannot_be_promoted(self):
        a,sa=pair(1)
        b,sb=pair(2)
        c,sc=pair(3,approved=False)
        sa["six_role_council"]["version"]="SIX_ROLE_PAPER_COUNCIL_V2_RISK_3_4_FROZEN"
        b["entry_ms"]=1800000001800
        b["status"]="open"
        out=update({},{"trades":[a,b,c]},[sa,sb,sc],1800000003000)
        self.assertEqual(out["total_selected"],0)
        self.assertFalse(out["live_orders_enabled"])

    def test_exits_release_budget_and_only_future_new_candidates_enter(self):
        a,sa=pair(1);b,sb=pair(2);c,sc=pair(3)
        state={}
        update(state,{"trades":[a,b,c]},[sa,sb],1800000003000)
        a["status"]="closed";a["entry_ms"]=1800003600000
        a["exit_ms"]=1800010800000;a["net_r"]=-1.1
        out=update(state,{"trades":[a,b,c]},[sc],1800000003000)
        self.assertEqual(out["closed"],1)
        self.assertEqual(out["fixed_reference_pct_pnl_descriptive"],-1.1)
        self.assertEqual(out["active_reserved_stop_risk_pct"],2.)
        self.assertEqual(out["total_selected"],3)

    def test_invalid_pre_entry_setups_release_risk_but_do_not_count_as_closes(self):
        dot,sdot=pair(1,symbol="DOT")
        dusk,sdusk=pair(2,symbol="DUSK")
        eth,seth=pair(3,symbol="ETH")
        state={}
        first=update(state,{"trades":[dot,dusk]},[sdot,sdusk],1800000003000)
        self.assertEqual(first["active_model_positions"],2)
        dot.update(status="closed",net_r=1.44745,entry_ms=1800003600000,
                   exit_ms=1800010800000)
        dusk.update(status="closed",net_r=2.07883,entry_ms=1800003600000,
                    exit_ms=1800010800000)
        second=update(state,{"trades":[dot,dusk,eth]},[seth],1800000003000)
        self.assertEqual(second["closed"],2)
        self.assertEqual(second["active_model_positions"],1)
        self.assertEqual(second["total_selected"],3)
        eth.update(status="invalid",reason="setup_touched_before_delayed_entry")
        third=update(state,{"trades":[dot,dusk,eth]},[],1800000004000)
        self.assertEqual(third["closed"],2)
        self.assertEqual(third["wins"],2)
        self.assertEqual(third["total_selected"],3)
        self.assertEqual(third["invalid_without_entry"],1)
        self.assertEqual(third["unverifiable_without_proven_fill"],0)
        self.assertEqual(third["active_model_positions"],0)
        self.assertEqual(third["active_reserved_stop_risk_pct"],0)
        self.assertEqual(third["active_open"],0)
        self.assertEqual(third["active_pending"],0)
        self.assertTrue(third["invalid_or_unverifiable_not_counted_towards_target"])
        self.assertEqual(third["invalid_entries_recent"][0]["symbol"],"ETH")
        self.assertEqual(third["invalid_entries_recent"][0]["reason"],
                         "setup_touched_before_delayed_entry")

    def test_old_pre_screened_source_never_claimed_pilot(self):
        a,sa=pair(1)
        sa["screen_observed_ms"]=a["earliest_entry_ms"]
        result=update({},{"trades":[a]},[sa],1800010000000)
        self.assertEqual(result["total_selected"],0)
        self.assertEqual(result["new_rejected_by_reason"]
                         ["REGISTRATION_NOT_PRE_FUTURE_ENTRY"],1)
