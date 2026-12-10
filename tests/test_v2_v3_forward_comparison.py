import unittest
from v2_v3_forward_comparison import update,KEY

def signal(ident,v2="PASS_SHADOW",v3="REJECT_SHADOW_V3"):
    return {"id":ident,"strategy":"EMA_PULLBACK_SHORT_1H","symbol":"BTC",
            "source":"BingX","screen_observed_ms":110,
            "entry_v2_shadow":{"rule_version":"V2_FROZEN_PIT","status":v2},
            "weak_entry_v3_shadow":{"version":"WEAK_ENTRY_V3_SHADOW_PIT",
                                    "status":v3,"reasons":["1H_EMA20_NOT_FALLING"] if v3.startswith("REJECT") else []}}

def trade(ident):
    return {"id":ident,"strategy":"EMA_PULLBACK_SHORT_1H","symbol":"BTC",
            "source":"BingX","entry_policy":"OBSERVED_NEXT_FUTURE_OPEN",
            "registered_at_ms":100,"earliest_entry_ms":200,
            "entry_ms":None,"status":"pending"}

class TestV2V3(unittest.TestCase):
    def test_prospective_and_settlement(self):
        state={};t=trade("x");paper={"trades":[t]}
        a=update(state,paper,[signal("x")])
        self.assertEqual(a["newly_tagged"],1)
        self.assertEqual(a["arms"]["V2_PASS"]["selected"],1)
        self.assertEqual(a["arms"]["V3_PASS"]["selected"],0)
        t.update(status="closed",entry_ms=200,net_r=1.5)
        b=update(state,paper,[signal("x")])
        self.assertEqual(b["newly_tagged"],0)
        self.assertEqual(b["arms"]["V2_PASS"]["net_r"],1.5)
        self.assertEqual(b["arms"]["V3_PASS"]["rejected_winners"],1)
    def test_no_backfill_after_entry(self):
        state={};t=trade("late");t["entry_ms"]=200;t["status"]="open"
        a=update(state,{"trades":[t]},[signal("late")])
        self.assertEqual(a["total_tagged"],0)
    def test_no_future_observation(self):
        state={};t=trade("late")
        s=signal("late");s["screen_observed_ms"]=210
        a=update(state,{"trades":[t]},[s])
        self.assertEqual(a["total_tagged"],0)

if __name__=="__main__":unittest.main()
