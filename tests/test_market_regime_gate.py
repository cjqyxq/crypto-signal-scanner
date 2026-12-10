"""Prospective, fail-closed 4H regime gate tests (no trading API)."""
import unittest
from copy import deepcopy

from market_regime_gate import VERSION, evaluate_candidate, summarize, STEP_4H
from paper_journal import register

H = 3_600_000
BASE = 1_800_000_000_000
BASE -= BASE % STEP_4H


def series(symbol, first=BASE, trend="UPTREND"):
    prices = ([(100. + i) for i in range(80)] if trend == "UPTREND"
              else [(200. - i) for i in range(80)] if trend == "DOWNTREND"
              else [100.] * 80)
    return [dict(t=first + i * STEP_4H, c=p) for i, p in enumerate(prices)]


def candidate(side="SHORT", symbol="SOL"):
    # Last 4H bar closes at BASE + 80 * 4H.
    close = BASE + 80 * STEP_4H
    return {"source": "BingX", "symbol": symbol, "frame": "1h",
            "side": side, "strategy": "EMA_PULLBACK_SHORT_1H" if side == "SHORT"
            else "WATCH_PHOENIX_PROXY_LONG_1H",
            "signal_open_ms": close - H,
            "reference_close": 100., "stop": 103. if side == "SHORT" else 97.,
            "take": 94. if side == "SHORT" else 106.}


def market(btc="DOWNTREND", eth="DOWNTREND", symbol="DOWNTREND"):
    return {("BTC", "4h"): series("BTC", trend=btc),
            ("ETH", "4h"): series("ETH", trend=eth),
            ("SOL", "4h"): series("SOL", trend=symbol)}


class MarketRegimeGateTests(unittest.TestCase):
    def test_short_only_all_bear(self):
        allowed = evaluate_candidate(candidate(), market())
        self.assertEqual(allowed["status"], "PRIMARY_PASS")
        self.assertTrue(allowed["primary_eligible"])
        self.assertFalse(allowed["live_allowed"])

    def test_short_blocked_on_transition_range_or_uptrend(self):
        for btc, eth, local in [
            ("UPTREND", "DOWNTREND", "DOWNTREND"),
            ("DOWNTREND", "UPTREND", "DOWNTREND"),
            ("DOWNTREND", "DOWNTREND", "UPTREND"),
            ("DOWNTREND", "RANGE", "DOWNTREND")]:
            with self.subTest(regimes=(btc, eth, local)):
                res = evaluate_candidate(candidate(), market(btc, eth, local))
                self.assertEqual(res["status"], "RESEARCH_ONLY")

    def test_long_only_all_bull(self):
        c = candidate(side="LONG")
        self.assertTrue(evaluate_candidate(c, market("UPTREND", "UPTREND", "UPTREND"))["primary_eligible"])
        self.assertFalse(evaluate_candidate(c, market("DOWNTREND", "UPTREND", "UPTREND"))["primary_eligible"])

    def test_missing_symbol_and_stale_are_not_approvals(self):
        m = market()
        del m[("SOL", "4h")]
        self.assertEqual(evaluate_candidate(candidate(), m)["status"], "RESEARCH_ONLY")
        m = market()
        m[("ETH", "4h")] = m[("ETH", "4h")][:-2]
        self.assertIn("ETH_4H_UNKNOWN", evaluate_candidate(candidate(), m)["reason"])

    def test_gap_in_native_4h_is_fail_closed(self):
        m = market()
        m[("SOL", "4h")].pop(-12)
        self.assertIn("SYMBOL_4H_UNKNOWN", evaluate_candidate(candidate(), m)["reason"])

    def test_future_4h_bar_does_not_change_old_signal(self):
        c = candidate()
        m = market()
        old = evaluate_candidate(c, m)
        changed = deepcopy(m)
        changed[("ETH", "4h")].append({
            "t": BASE + 80 * STEP_4H, "c": 1000000.})
        self.assertEqual(old, evaluate_candidate(c, changed))

    def test_4h_not_closed_by_signal_time_excluded(self):
        c = candidate()
        # Close 1H before last 4H bar closes, so prior 4H close is 3H old.
        c["signal_open_ms"] -= H
        m = market()
        res = evaluate_candidate(c, m)
        self.assertEqual(res["views"]["btc_4h"], "DOWNTREND")
        self.assertFalse(res["live_allowed"])

    def test_invalid_source_and_missing_time(self):
        c = candidate()
        c["source"] = "Bitget"
        self.assertFalse(evaluate_candidate(c, market())["primary_eligible"])
        c = candidate()
        c.pop("signal_open_ms")
        self.assertFalse(evaluate_candidate(c, market())["primary_eligible"])

    def test_raw_paper_retains_regime_label_and_separate_summary(self):
        c = candidate()
        label = evaluate_candidate(c, market("UPTREND", "DOWNTREND", "DOWNTREND"))
        c["market_regime_gate"] = label
        journal = {"trades": []}
        observed = c["signal_open_ms"] + H + 1000
        self.assertTrue(register(journal, {**c, "registered_at_ms": observed}))
        row = journal["trades"][0]
        self.assertEqual(row["market_regime_gate"]["version"], VERSION)
        self.assertFalse(row["primary_regime_eligible"])
        report = summarize(journal)
        self.assertEqual(report["research_only_not_primary"]["registered"], 1)
        self.assertEqual(report["primary_eligible_research_not_live"]["registered"], 0)
        self.assertFalse(report["live_trading_enabled"])

if __name__ == "__main__":
    unittest.main()
