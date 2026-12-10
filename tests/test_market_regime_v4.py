import unittest
from market_regime_v4 import classify, evaluate

class V4Tests(unittest.TestCase):
    def test_unknown(self):
        self.assertEqual(classify([1, 2])["regime"], "UNKNOWN")
    def test_up(self):
        self.assertEqual(classify([100 + i for i in range(80)])["regime"], "UPTREND")
    def test_down(self):
        self.assertEqual(classify([200 - i for i in range(80)])["regime"], "DOWNTREND")
    def test_btc_down_does_not_block_local_long(self):
        up = [100 + i for i in range(80)]
        down = [200 - i for i in range(80)]
        result = evaluate(down, down, down, down, up)
        self.assertIn("EMA_PULLBACK_LONG", result["research_candidates"])
        self.assertFalse(result["risk_permission"])

if __name__ == "__main__":
    unittest.main()
