"""No destructive statistics resets and strict new-only epoch."""
import copy
import unittest
from active_paper_scoreboard import build,EPOCH_MS,VERSION
from strategy_quarantine import QUARANTINED, PAUSED, DISABLED

ACTIVE=("EMA_PULLBACK_SHORT_1H", "ROLLING_VWAP_REV_SHORT_15M",
        "BULL_TREND_V1_EMA_PULLBACK_LONG_1H")


def record(name,when,value,st="closed",legacy=False):
    return {
        "id":f"{name}:{when}", "strategy":name, "status":st,
        "entry_policy":"LEGACY_NEXT_OPEN_UNOBSERVED" if legacy
              else "OBSERVED_NEXT_FUTURE_OPEN",
        "registered_at_ms":None if legacy else when,
        "net_r":value,"exit_ms":when+3_600_000 if st=="closed" else None,
    }


class ActiveScoreboardTests(unittest.TestCase):
    def test_clean_epoch_excludes_prior_active_and_all_archived(self):
        q=next(name for name in QUARANTINED if name in DISABLED)
        p=next(name for name in PAUSED if name in DISABLED)
        rows=[
            record(ACTIVE[0],EPOCH_MS-10_000,8.2),
            record(ACTIVE[0],EPOCH_MS,1.5),
            record(ACTIVE[1],EPOCH_MS+10_000,-1.0),
            record(ACTIVE[1],EPOCH_MS+20_000,None,st="pending"),
            record(q,EPOCH_MS+30_000,-8.0),
            record(p,EPOCH_MS+40_000,-1.0),
            record(ACTIVE[0],EPOCH_MS-100_000,99.0,legacy=True),
        ]
        orig=copy.deepcopy(rows)
        report=build({"trades":rows},ACTIVE)
        self.assertEqual(report["version"],VERSION)
        self.assertEqual(rows,orig)
        new=report["fresh_active"]["totals_descriptive_not_portfolio"]
        self.assertEqual(new["closed"],2)
        self.assertEqual(new["net_r"],.5)
        self.assertEqual(new["pending"],1)
        self.assertEqual(new["registered"],3)
        self.assertEqual(report["active_prior_reference"]
                         ["totals_descriptive_not_portfolio"]["net_r"],8.2)
        self.assertEqual(report["disabled_archive"]
                         ["totals_descriptive_not_portfolio"]["net_r"],-9.0)
        self.assertEqual(report["legacy_or_unscoped"]
                         ["historical_unverified_entry_records"],1)

    def test_no_data_reports_zero_not_fake_profit_factor(self):
        r=build({"trades":[]},ACTIVE)
        a=r["fresh_active"]
        self.assertEqual(a["models_total"],3)
        self.assertEqual(a["models_with_closed"],0)
        self.assertEqual(a["by_strategy"][ACTIVE[0]]["closed"],0)
        self.assertIsNone(a["by_strategy"][ACTIVE[0]]["profit_factor"])
        self.assertIsNone(a["by_strategy"][ACTIVE[0]]["mean_net_r"])
        self.assertFalse(r["live_enabled"])

    def test_historical_losing_trade_settles_later_but_not_in_fresh(self):
        q=next(name for name in QUARANTINED if name in DISABLED)
        a=record(q,EPOCH_MS-3_600_000,-3.0)
        b=record(ACTIVE[0],EPOCH_MS-1000,1.0)
        report=build({"trades":[a,b]},ACTIVE)
        self.assertEqual(report["fresh_active"]["totals_descriptive_not_portfolio"]["closed"],0)
        self.assertEqual(report["disabled_archive"]["totals_descriptive_not_portfolio"]["net_r"],-3.0)
        self.assertEqual(report["active_prior_reference"]["totals_descriptive_not_portfolio"]["closed"],1)

    def test_unrecognized_model_not_used_to_clean_active_performance(self):
        rows=[record("UNKNOWN_MODEL",EPOCH_MS+20_000,1000.0)]
        report=build({"trades":rows},ACTIVE)
        self.assertEqual(report["fresh_active"]["totals_descriptive_not_portfolio"]["closed"],0)
        self.assertEqual(report["legacy_or_unscoped"]["other_strategy_records"],1)

    def test_prospective_no_profit_factor_when_no_losses(self):
        rows=[record(ACTIVE[0],EPOCH_MS+10000,2.2)]
        report=build({"trades":rows},ACTIVE)
        d=report["fresh_active"]["by_strategy"][ACTIVE[0]]
        self.assertEqual(d["closed"],1)
        self.assertEqual(d["wins"],1)
        self.assertIsNone(d["profit_factor"])
        self.assertEqual(d["profit_factor_note"],"UNDEFINED_NO_LOSING_TRADES")
