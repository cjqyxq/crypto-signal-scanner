"""PIT/frozen SMC research variants; no execution or artificial fills."""
import unittest
from smc_probes import latest, at_signal, OB, FVG, BOTH, NAMES, STEP, VERSION
from paper_journal import register, advance

BASE = 1_800_000_000_000 - 1_800_000_000_000 % STEP


def bar(i, o=100., c=100., h=100.8, l=99.2, v=100.):
    return dict(t=BASE + i * STEP, o=o, c=c, h=h, l=l, v=v)


def fixture(with_ob=True, with_fvg=True):
    rows = [bar(i) for i in range(140)]
    rows[128] = bar(128, 99.2, 99.5, 100.3, 98.0)
    rows[129] = bar(129, 99.4, 99.8, 100.4, 99.0)
    rows[130] = bar(130, 99.4, 99.8, 100.4, 99.0)
    rows[131] = bar(131, 99.4, 99.8, 100.5, 99.0)
    rows[132] = bar(132, 99.6, 99.9, 100.5, 99.4)
    if with_ob:
        rows[133] = bar(133, 99.5, 100.0, 100.5, 99.2)
    else:
        rows[133] = bar(133, 100.5, 100.0, 100.6, 99.2)
    if with_fvg:
        rows[134] = bar(134, 98.5, 97.6, 98.6, 97.2, 200.)
    else:
        rows[134] = bar(134, 99.7, 97.6, 100.0, 97.2, 200.)
    for i in range(135, 139):
        rows[i] = bar(i, 97.7, 97.5, 98.1, 97.0)
    rows[139] = bar(139, 99.6, 97.5, 100.7, 97.3, 210.)
    return rows


class SMCProbesTests(unittest.TestCase):
    def test_three_independent_arms_on_same_confirmed_bos_and_retest(self):
        rows = fixture()
        setups, statuses = latest("TEST", {("TEST", "15m"): rows})
        self.assertEqual({x["strategy"] for x in setups}, set(NAMES))
        self.assertTrue(all(x == "CANDIDATE" for x in statuses.values()))
        for setup in setups:
            self.assertEqual(setup["source"], "BingX")
            self.assertEqual(setup["frame"], "15m")
            self.assertEqual(setup["side"], "SHORT")
            self.assertFalse(setup["live_allowed"])
            self.assertEqual(setup["smc_rule_version"], VERSION)
            self.assertGreater(setup["stop"], setup["reference_close"])
            self.assertLess(setup["take"], setup["reference_close"])
            self.assertAlmostEqual((setup["reference_close"] - setup["take"]) /
                                   (setup["stop"] - setup["reference_close"]), 3)
            self.assertLess(setup["smc_evidence"]["confirmed_swing_open_ms"],
                            setup["smc_evidence"]["bos_bar_open_ms"])

    def test_ob_only_does_not_pretend_fvg(self):
        setups, _ = latest("TEST", {("TEST", "15m"): fixture(with_fvg=False)})
        self.assertEqual({x["strategy"] for x in setups}, {OB})

    def test_fvg_only_does_not_pretend_order_block(self):
        rows = fixture(with_ob=False)
        # Explicitly remove bullish bodies from every pre-BOS OB candidate.
        # Otherwise an earlier bullish body is legitimately the order block.
        for i in range(128, 134):
            rows[i]["o"] = rows[i]["c"] + 0.3
            rows[i]["h"] = max(rows[i]["h"], rows[i]["o"] + 0.1)
        setups, _ = latest("TEST", {("TEST", "15m"): rows})
        self.assertEqual({x["strategy"] for x in setups}, {FVG})

    def test_missing_and_non_native_candles_never_create_signals(self):
        self.assertEqual(latest("TEST", {})[0], [])
        rows = fixture()[:40]
        self.assertEqual(latest("TEST", {("TEST", "15m"): rows})[0], [])
        rows = fixture()
        rows[-2]["t"] += 60_000
        self.assertEqual(latest("TEST", {("TEST", "15m"): rows})[0], [])

    def test_retest_must_happen_after_break_and_on_signal_candle(self):
        rows = fixture()
        rows[-1] = bar(139, 97.8, 97.5, 98.1, 97.2, 210.)
        self.assertEqual(latest("TEST", {("TEST", "15m"): rows})[0], [])
        rows = fixture()
        rows[138] = bar(138, 98.1, 97.5, 100.7, 97.2)
        self.assertEqual(latest("TEST", {("TEST", "15m"): rows})[0], [])

    def test_as_of_cutoff_does_not_see_future_candles(self):
        rows = fixture()
        signal_time = rows[-1]["t"]
        baseline, _ = at_signal("TEST", {("TEST", "15m"): rows}, signal_time)
        rows.append(bar(140, 90., 120., 130., 85., 10000.))
        after, _ = at_signal("TEST", {("TEST", "15m"): rows}, signal_time)
        self.assertEqual(baseline, after)

    def test_only_prospective_paper_no_same_candle_fill(self):
        rows = fixture()
        setups, _ = latest("TEST", {("TEST", "15m"): rows})
        signal_ms = rows[-1]["t"]
        journal = {"trades": []}
        for z in setups:
            self.assertTrue(register(journal, dict(z, registered_at_ms=signal_ms+STEP+40_000)))
            self.assertFalse(register(journal, dict(z, registered_at_ms=signal_ms+STEP+40_000)))
        self.assertEqual(len(journal["trades"]), 3)
        for rec in journal["trades"]:
            self.assertEqual(rec["entry_policy"], "OBSERVED_NEXT_FUTURE_OPEN")
            self.assertEqual(rec["status"], "pending")
            self.assertEqual(rec["smc_rule_version"], VERSION)
        advance(journal, {("TEST", "15m"): rows})
        self.assertTrue(all(z["status"] == "pending" for z in journal["trades"]))
        # Same symbol/strategy must not overlap a still pending virtual trade.
        follow = dict(setups[0], signal_open_ms=signal_ms+STEP)
        self.assertFalse(register(journal, follow))
