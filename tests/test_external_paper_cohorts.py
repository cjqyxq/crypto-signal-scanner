import unittest
from external_paper_cohorts import update_cohorts

class CohortTests(unittest.TestCase):
    def test_prospective_only_and_no_alpha_claim(self):
        obs={"status":"OBSERVATIONAL_ONLY","observed_at_utc":"2026-11-21T22:00:00Z",
             "source_statuses":{x:"OBSERVED" for x in ("news","bitcoin","ethereum","solana")}}
        trade={"id":"BTC:1h:TEST:100","symbol":"BTC","strategy":"TEST",
               "status":"pending","entry_policy":"OBSERVED_NEXT_FUTURE_OPEN"}
        ledger,report=update_cohorts({},[trade],{"trades":[trade]},obs,"2026-11-21T22:01:00Z")
        self.assertEqual(report["tagged_this_scan"],1)
        self.assertFalse(report["causal_news_or_whale_alpha_proven"])
        self.assertEqual(ledger["records"][0]["cohort"],"SOURCES_AVAILABLE")
        ledger,report=update_cohorts(ledger,[trade],{"trades":[trade]},obs,"2026-11-21T22:02:00Z")
        self.assertEqual(report["tagged_this_scan"],0)
        self.assertEqual(report["total_tagged"],1)
    def test_future_outcomes_only(self):
        obs={"status":"NOT_AVAILABLE"}
        trade={"id":"x","symbol":"SOL","strategy":"TEST","status":"pending",
               "entry_policy":"OBSERVED_NEXT_FUTURE_OPEN"}
        ledger,_=update_cohorts({},[trade],{"trades":[trade]},obs,"now")
        trade.update(status="closed",net_r=1.25)
        _,report=update_cohorts(ledger,[],{"trades":[trade]},obs,"later")
        self.assertEqual(report["closed_cohorts"]["SOURCES_INCOMPLETE"]["net_r"],1.25)
        self.assertFalse(report["news_whale_trade_filter_enabled"])
if __name__=="__main__":unittest.main()
