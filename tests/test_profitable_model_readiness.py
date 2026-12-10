"""No-network tests for rank/readiness of multiple profitable PAPER models."""
import unittest
from profitable_model_readiness import build


def fixture():
    return (
        {"fresh_active_raw_cohort_not_portfolio":{"models":{
            "EMA_PULLBACK_SHORT_1H":{"closed":23,"wins":19,"losses":4,"sum_raw_r":21.26271},
            "BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H":{
                "closed":64,"wins":55,"losses":9,"sum_raw_r":57.57781},
            "ROLLING_VWAP_REV_SHORT_15M":{
                "closed":2,"wins":2,"losses":0,"sum_raw_r":2.9267}}},
         "independent_historical_cost_research_not_v2_v3":{
             "EMA_PULLBACK_SHORT_1H":{"extra_50bps_each_side_net_r":-4.0171},
             "BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H":{
                 "extra_50bps_each_side_net_r":21.3747}}},
        {"arms":{
            "FIRST_SEEN":{"closed":7,"wins":6,"losses":1,"net_r_selected":7.6966},
            "COUNCIL_V3":{"closed":2,"wins":2,"losses":0,
                           "net_r_selected":3.52628}}},
        {"arms":{
            "BOUNCE_ONLY_2SLOT":{"closed":0,"wins":0,"losses":0,
                                 "sum_closed_model_R":0},
            "BOUNCE_EMA_2SLOT":{"closed":0,"wins":0,"losses":0,
                                 "sum_closed_model_R":0}}})


class ReadinessTests(unittest.TestCase):
    def test_ema_bounce_priority_and_vwap_watch(self):
        d=build(*fixture())
        self.assertFalse(d["live_order_execution_enabled"])
        self.assertTrue(d["v3_is_selection_filter_not_standalone_strategy"])
        models={m["model"]:m for m in d["model_rows"]}
        self.assertEqual(models["EMA_PULLBACK_SHORT_1H"]["raw_to_30_closed"],7)
        self.assertTrue(models["EMA_PULLBACK_SHORT_1H"]["high_cost_stress_warning"])
        self.assertEqual(models["BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H"]["raw_to_30_closed"],0)
        self.assertEqual(models["BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H"]["raw_30_gate"],
                         "HISTORICAL_MODEL_REVIEW_ONLY_NO_LIVE")
        self.assertEqual(models["ROLLING_VWAP_REV_SHORT_15M"]["priority"],"WATCH")

    def test_portfolio_vs_raw_samples_never_mixed(self):
        d=build(*fixture())
        p={p["name"]:p for p in d["parallel_portfolio_rows"]}
        self.assertEqual(p["EMA_VWAP_FIRST_SEEN_2SLOT"]["closed_at_1pct_per_trade_shadow"],7)
        self.assertEqual(p["EMA_VWAP_FIRST_SEEN_2SLOT"]["missing_until_first_10_closed"],3)
        self.assertEqual(p["BOUNCE_ONLY_2SLOT"]["closed_at_1pct_per_trade_shadow"],0)
        self.assertEqual(p["EMA_BOUNCE_2SLOT"]["missing_until_30_closed"],30)
        self.assertEqual(p["FROZEN_V3_CONTROL"]["closed_at_1pct_per_trade_shadow"],2)
        self.assertEqual(p["EMA_VWAP_FIRST_SEEN_2SLOT"]["model_cohort"],"EMA_AND_VWAP")
        self.assertTrue(d["overlapping_events_not_additive"])

    def test_counters_without_data_fail_closed(self):
        d=build({}, {}, {})
        self.assertEqual(d["model_rows"][0]["raw_closed_non_portfolio"],0)
        self.assertEqual(d["parallel_portfolio_rows"][0]["closed_at_1pct_per_trade_shadow"],0)
        self.assertEqual(d["model_rows"][0]["raw_sum_model_r_not_account_pct"],None)
        self.assertFalse(d["live_order_execution_enabled"])

    def test_10_and_30_checkpoints_not_auto_live(self):
        r,l,b=fixture()
        l["arms"]["FIRST_SEEN"]["closed"]=10
        d=build(r,l,b)
        self.assertEqual(d["parallel_portfolio_rows"][0]["review_stage"],
                         "10_CLOSED_PRELIMINARY_REVIEW")
        l["arms"]["FIRST_SEEN"]["closed"]=31
        d=build(r,l,b)
        self.assertEqual(d["parallel_portfolio_rows"][0]["review_stage"],
                         "30_CLOSED_REQUIRES_COST_REGIME_INDEPENDENCE_AUDIT")
        self.assertTrue(d["pilot_proposed_only_no_permission_to_trade"])


if __name__=="__main__":
    unittest.main()
