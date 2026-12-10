import unittest
from strategy_tournament import score_trades

class TournamentTests(unittest.TestCase):
    def test_costs_and_drawdown(self):
        t = [{"strategy":"A","realized_r":2,"fee_r":0.2,"slippage_r":0.1,"closed_at_ms":1},
             {"strategy":"A","realized_r":-1,"fee_r":0.2,"slippage_r":0.1,"closed_at_ms":2}]
        a = score_trades(t, min_closed=2)["results"][0]
        self.assertEqual(a["net_r"], 0.4)
        self.assertEqual(a["max_closed_drawdown_r"], 1.3)
        self.assertTrue(a["eligible_for_ranking"])
    def test_incomplete_ignored(self):
        self.assertEqual(score_trades([{"strategy":"A","realized_r":5}])["results"], [])
    def test_min_sample(self):
        t = [{"strategy":"B","realized_r":1,"closed_at_ms":1}]
        self.assertFalse(score_trades(t)["results"][0]["eligible_for_ranking"])

if __name__ == "__main__":
    unittest.main()
