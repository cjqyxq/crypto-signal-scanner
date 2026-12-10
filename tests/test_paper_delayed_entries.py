"""Prospective PAPER entry must be strictly after scanner actually observed signal."""
import unittest
from paper_journal import register,advance,summary

H=3600000
BASE=1800000000000-(1800000000000%H)

def bar(t):
    return {'t':t,'o':100.,'h':101.,'l':99.,'c':100.5,'v':100.}

def setup(obs=None):
    x={'symbol':'BTC','frame':'1h','strategy':'EMA_PULLBACK_LONG_1H',
       'side':'LONG','source':'BingX','signal_open_ms':BASE,
       'reference_close':100.,'stop':95.,'take':104.}
    if obs is not None:x['registered_at_ms']=obs
    return x

class DelayedPaperTests(unittest.TestCase):
    def test_does_not_fake_fill_before_registration(self):
        journal={'trades':[]}
        observed=BASE+H+25*60000
        self.assertTrue(register(journal,setup(observed)))
        r=journal['trades'][0]
        self.assertEqual(r['earliest_entry_ms'],BASE+2*H)
        self.assertEqual(r['entry_policy'],'OBSERVED_NEXT_FUTURE_OPEN')
        advance(journal,{('BTC','1h'):[bar(BASE),bar(BASE+H)]})
        self.assertEqual(r['status'],'pending')
        self.assertIsNone(r['entry_ms'])
        self.assertEqual(r['last_processed_ms'],BASE+H)
        advance(journal,{('BTC','1h'):[bar(BASE),bar(BASE+H),bar(BASE+2*H)]})
        self.assertEqual(r['status'],'open')
        self.assertEqual(r['entry_ms'],BASE+2*H)
        self.assertEqual(r['bars_held'],1)

    def test_cancel_if_original_bracket_touched_during_wait(self):
        journal={'trades':[]}
        self.assertTrue(register(journal,setup(BASE+H+25*60000)))
        breached=bar(BASE+H)
        breached['h']=105.
        advance(journal,{('BTC','1h'):[bar(BASE),breached]})
        r=journal['trades'][0]
        self.assertEqual(r['status'],'invalid')
        self.assertEqual(r['reason'],'setup_touched_before_delayed_entry')

    def test_cancel_if_delayed_open_above_target(self):
        journal={'trades':[]}
        self.assertTrue(register(journal,setup(BASE+H+25*60000)))
        delayed=bar(BASE+2*H)
        delayed.update(o=107.,h=108.,l=106.,c=107.)
        advance(journal,{('BTC','1h'):[bar(BASE),bar(BASE+H),delayed]})
        r=journal['trades'][0]
        self.assertEqual(r['status'],'invalid')
        self.assertEqual(r['reason'],'delayed_entry_outside_bracket')

    def test_reject_stale_outdated_signals(self):
        self.assertFalse(register({'trades':[]},setup(BASE+2*H+1)))
        self.assertFalse(register({'trades':[]},setup(BASE+H-1)))

    def test_preserve_old_journal_distinction(self):
        journal={'trades':[]}
        self.assertTrue(register(journal,setup()))
        r=journal['trades'][0]
        self.assertEqual(r['entry_policy'],'LEGACY_NEXT_OPEN_UNOBSERVED')
        advance(journal,{('BTC','1h'):[bar(BASE),bar(BASE+H)]})
        self.assertEqual(r['entry_ms'],BASE+H)

    def test_summary_reports_legacy_separately(self):
        journal={'trades':[]}
        self.assertTrue(register(journal,setup(BASE+H+120000)))
        x=summary(journal)['EMA_PULLBACK_LONG_1H']
        self.assertEqual(x['closed_with_timestamped_future_entry'],0)
        self.assertEqual(x['closed_legacy_unverified_entry'],0)
