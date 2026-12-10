"""Read-only prospective Bounce capacity cohort invariants."""
import unittest
from bounce_capacity_paper import ARMS, BOUNCE, EMA, update, VERSION


def make(symbol, strategy, when, net_r=1.5, strict=True):
    ident=f"{symbol}:1h:{strategy}:{when-3_600_000}"
    rec={"id":ident,"symbol":symbol,"strategy":strategy,
         "source":"BingX","entry_policy":"OBSERVED_NEXT_FUTURE_OPEN",
         "registered_at_ms":when-1000,"earliest_entry_ms":when+60_000,
         "status":"pending","entry_ms":None}
    label={"id":ident,"symbol":symbol,"strategy":strategy,
           "source":"BingX","screen_observed_ms":when,
           "execution":"CURRENT_SNAPSHOT_PASS_NOT_EXECUTION_PROOF" if strict else "NO_SYNCHRONIZED_BOOK_EVIDENCE",
           "six_role_council":{"skeptic":{"three_independent_objections":[
               {"check":"LIQUIDITY_AND_FILL",
                "finding":"PUBLIC_SNAPSHOT_ACCEPTABLE_NOT_FILL_PROOF" if strict else "UNVERIFIED"}]}}}
    return rec,label


class BouncePaperTests(unittest.TestCase):
    def test_same_timestamp_alts_cannot_take_35_positions(self):
        st={}; raws=[]; labels=[]
        for i in range(35):
            r,s=make(f"ALT{i:02}",BOUNCE,100_000)
            raws.append(r);labels.append(s)
        out=update(st,{"trades":raws},labels,100_100)
        for a in ARMS:
            self.assertEqual(out["arms"][a]["selected"],2)
            self.assertEqual(out["arms"][a]["closed"],0)
            self.assertEqual(out["arms"][a]["active_reserved_stop_risk_pct"],2)
        for r in raws:
            r.update(status="closed",net_r=1.25,exit_ms=400_000,entry_ms=160_000)
        out=update(st,{"trades":raws},[],500_000)
        self.assertEqual(out["arms"]["BOUNCE_ONLY_2SLOT"]["closed"],2)
        self.assertEqual(out["arms"]["BOUNCE_ONLY_2SLOT"]["sum_closed_model_R"],2.5)
        self.assertEqual(out["arms"]["BOUNCE_ONLY_2SLOT"]["screened_prospectively"],35)
        self.assertFalse(out["live_orders_enabled"])

    def test_book_gate_and_no_backfill(self):
        st={}
        r1,s1=make("BTC",EMA,100_000,strict=False)
        r2,s2=make("ETH",BOUNCE,100_000,strict=True)
        out=update(st,{"trades":[r1,r2]},[s1,s2],101_000)
        self.assertEqual(out["arms"]["BOUNCE_ONLY_2SLOT"]["selected"],1)
        self.assertEqual(out["arms"]["BOUNCE_EMA_2SLOT"]["selected"],2)
        self.assertEqual(out["arms"]["BOUNCE_EMA_PUBLIC_BOOK_2SLOT"]["selected"],1)
        self.assertEqual(out["arms"]["BOUNCE_EMA_PUBLIC_BOOK_2SLOT"]["rejection_counts"]["BLOCK_BOOK_NOT_VERIFIED"],1)
        r1["status"]="closed";r1["net_r"]=9.;r1["exit_ms"]=200_000
        # Re-screening the same known winner must not change selection in BOOK.
        out=update(st,{"trades":[r1,r2]},[s1,s2],300_000)
        self.assertEqual(out["arms"]["BOUNCE_EMA_PUBLIC_BOOK_2SLOT"]["selected"],1)
        self.assertEqual(out["arms"]["BOUNCE_EMA_PUBLIC_BOOK_2SLOT"]["closed"],0)
        self.assertEqual(out["arms"]["BOUNCE_EMA_2SLOT"]["closed"],1)

    def test_preentry_guard_and_no_duplicate_symbol(self):
        st={}
        r1,s1=make("SOL",EMA,100_000)
        r2,s2=make("SOL",BOUNCE,100_000)
        r3,s3=make("ADA",BOUNCE,100_000)
        bad,late=make("LATE",BOUNCE,100_000)
        bad["earliest_entry_ms"]=99_999
        out=update(st,{"trades":[r1,r2,r3,bad]},[s1,s2,s3,late],101_000)
        self.assertEqual(out["invalid_first_observations_not_enrolled"],1)
        self.assertEqual(out["arms"]["BOUNCE_EMA_2SLOT"]["selected"],2)
        self.assertEqual(out["arms"]["BOUNCE_EMA_2SLOT"]["rejection_counts"]["BLOCK_SAME_SYMBOL"],1)
        # invalid entry releases a slot, but never counts as a closed loser
        r2["status"]="invalid"
        newer,nsc=make("AVAX",BOUNCE,200_000)
        out=update(st,{"trades":[r1,r2,r3,newer]},[nsc],201_000)
        self.assertEqual(out["arms"]["BOUNCE_EMA_2SLOT"]["selected"],3)
        self.assertEqual(out["arms"]["BOUNCE_EMA_2SLOT"]["closed"],0)
        self.assertEqual(out["arms"]["BOUNCE_EMA_2SLOT"]["invalid_before_fill"],1)

    def test_frozen_version_fails_closed(self):
        st={"bounce_capacity_forward_v1":{"version":"DIFFERENT","arms":{}}}
        with self.assertRaisesRegex(ValueError,"frozen"):
            update(st,{"trades":[]},[],100)

if __name__=="__main__":
    unittest.main()
