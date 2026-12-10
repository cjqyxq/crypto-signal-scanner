"""Ten-close PAPER progress, no hindsight, fees/slippage stress, no trading."""
import copy
import unittest
from active_paper_scoreboard import EPOCH_MS
from portfolio_pilot import STATE_KEY as PILOT_KEY
from portfolio_selection_lab import STATE_KEY as LAB_KEY, ARMS
from research_review import build

T=EPOCH_MS+3_600_000


def sample(i, status="closed", value=1., model="EMA_PULLBACK_SHORT_1H"):
    registered=T+i*100_000
    future=registered+3_600_000
    ident=f"TEST{i}:1h:{model}:{registered}"
    trade={"id":ident, "symbol":f"TEST{i}", "strategy":model,
           "side":"SHORT","source":"BingX",
           "entry_policy":"OBSERVED_NEXT_FUTURE_OPEN",
           "registered_at_ms":registered,
           "earliest_entry_ms":future,
           "status":status,
           "entry_ms":future if status=="closed" else None,
           "exit_ms":future+3_600_000 if status=="closed" else None,
           "entry":100., "stop":102.,
           "net_r":value if status=="closed" else None}
    event={"id":ident, "symbol":f"TEST{i}", "risk_pct":1.,
           "selected_at_ms":registered+1000}
    lab={"id":ident, "symbol":f"TEST{i}", "risk_pct":1.,
         "screen_observed_ms":registered+1000,"decision":"SELECTED"}
    return trade,event,lab


class ResearchReviewTests(unittest.TestCase):
    def test_ten_twenty_checkpoints_and_one_model_per_cohort(self):
        triples=[sample(i,value=1. if i%2==0 else -0.5)
                 for i in range(23)]
        trades=[x[0] for x in triples]
        pilot=[x[1] for x in triples]
        lab=[x[2] for x in triples]
        # Different signals will exit in timestamp order, after registration.
        state={PILOT_KEY:{"selected":pilot},
               LAB_KEY:{"arms":{arm:{"events":lab} for arm in ARMS}}}
        before=copy.deepcopy((state,trades))
        report=build(state,{"trades":trades},{})
        v3=report["primary_v3"]
        self.assertEqual(v3["closed"],23)
        self.assertEqual(v3["next_checkpoint_at_closed"],30)
        self.assertEqual(v3["remaining_until_next_checkpoint"],7)
        self.assertEqual([x["at_closed"] for x in v3["completed_checkpoints"]],
                         [10,20])
        self.assertEqual(v3["completed_checkpoints"][0]["wins"],5)
        self.assertEqual(v3["completed_checkpoints"][0]
                         ["fixed_reference_pct_net_model"],2.5)
        self.assertEqual(report["parallel_frozen_selection_arms"]
                         ["COUNCIL_V3"]["closed"],23)
        self.assertEqual(report["fresh_active_raw_cohort_not_portfolio"]
                         ["closed"],23)
        self.assertEqual((state,trades),before)
        self.assertFalse(report["auto_strategy_promotion"])
        self.assertFalse(report["auto_risk_increase"])
        self.assertFalse(report["exchange_order_placement"])

    def test_invalid_pending_and_old_hindsight_cannot_be_closed_v3(self):
        a,ea,la=sample(1)
        b,eb,lb=sample(2,status="invalid")
        c,ec,lc=sample(3,status="pending")
        d,ed,ld=sample(4)
        ed["selected_at_ms"]=d["entry_ms"]+1  # future screen cannot select
        ld["screen_observed_ms"]=d["entry_ms"]+1
        old,eo,lo=sample(5)
        old["entry_policy"]="LEGACY_NEXT_OPEN_UNOBSERVED"
        state={PILOT_KEY:{"selected":[ea,eb,ec,ed,eo]},
               LAB_KEY:{"arms":{"COUNCIL_V3":
                                    {"events":[la,lb,lc,ld,lo]}}}}
        report=build(state,{"trades":[a,b,c,d,old]}, {})
        v3=report["primary_v3"]
        self.assertEqual(v3["closed"],1)
        self.assertEqual(v3["selected_status_counts"],
                         {"closed":3,"invalid":1,"pending":1})
        self.assertEqual(v3["completed_checkpoints"],[])
        self.assertEqual(v3["next_checkpoint_at_closed"],10)
        self.assertEqual(report["parallel_frozen_selection_arms"]
                         ["COUNCIL_V3"]["closed"],1)
        # Raw cohort may include d but historical/legacy old is excluded.
        self.assertEqual(report["fresh_active_raw_cohort_not_portfolio"]
                         ["closed"],2)

    def test_incremental_cost_stress_15_and_50_basis_points(self):
        trade,event,lab=sample(1,value=1.)
        state={PILOT_KEY:{"selected":[event]}}
        out=build(state,{"trades":[trade]}, {})["primary_v3"]
        stress=out["cost_stress"]
        self.assertEqual(stress["status"],"AVAILABLE_MODEL_ONLY")
        self.assertEqual(stress["fixed_reference_pct_net_if_extra_15bps_each_side"],0.85)
        self.assertEqual(stress["fixed_reference_pct_net_if_extra_50bps_each_side"],0.5)
        self.assertTrue(stress["already_includes_raw_paper_assumptions"])

    def test_no_stop_suppresses_false_cost_claim(self):
        trade,event,_=sample(1)
        trade["stop"]=None
        s=build({PILOT_KEY:{"selected":[event]}},{"trades":[trade]}, {})[
            "primary_v3"]["cost_stress"]
        self.assertIsNone(s["fixed_reference_pct_net_if_extra_50bps_each_side"])
        self.assertEqual(s["status"],"INCOMPLETE_ENTRY_OR_STOP_DATA")

    def test_historical_legacy_comparison_separate_not_retroactive_v3(self):
        alpha={"execution_delay_and_costs":{"by_model":{
            "EMA_PULLBACK_SHORT_1H":{"closed":67,"baseline_net_r":24,
                "stress":{"15bps_extra_each_side_net_r":14,
                          "50bps_extra_each_side_net_r":-9},
                "review_gate":"REVIEW_ONLY"}}}}
        rep=build({},{"trades":[]},alpha)
        self.assertEqual(rep["primary_v3"]["closed"],0)
        self.assertEqual(rep["parallel_frozen_selection_arms"]
                         ["V2_ONLY"]["closed"],0)
        hist=rep["independent_historical_cost_research_not_v2_v3"]
        self.assertEqual(hist["EMA_PULLBACK_SHORT_1H"]
                         ["extra_50bps_each_side_net_r"],-9)
        self.assertTrue(hist["EMA_PULLBACK_SHORT_1H"]["not_portfolio_and_not_live"])

    def test_thirty_is_research_only_not_live(self):
        triples=[sample(i) for i in range(30)]
        report=build({PILOT_KEY:{"selected":[x[1] for x in triples]}},
                     {"trades":[x[0] for x in triples]}, {})
        v3=report["primary_v3"]
        self.assertEqual(v3["next_checkpoint_at_closed"],40)
        self.assertEqual([m["at_closed"] for m in v3["completed_checkpoints"]],
                         [10,20,30])
        self.assertEqual(v3["sample_gate"],"REVIEW_ONLY_NEVER_AUTO_LIVE")
        self.assertFalse(report["auto_strategy_promotion"])


if __name__ == "__main__":
    unittest.main()
