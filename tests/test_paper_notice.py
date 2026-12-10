"""Prevent Telegram literal backslash n and misleading unregistered probes."""
import unittest
from paper_notice import prepare

def example(symbol,side='SHORT',time=1800000000000):
    return {'symbol':symbol,'frame':'1h','side':side,
            'strategy':'BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H',
            'signal_open_ms':time}

class PaperNoticeTests(unittest.TestCase):
    def test_real_newlines_and_only_research_labels(self):
        k,msg=prepare([example('CVX')])
        self.assertTrue(k.startswith('PAPER_BATCH:'))
        self.assertIn('\n• CVX ↓ 1h:',msg)
        self.assertNotIn('\\\\n',msg)
        self.assertIn('Реальные ордера выключены',msg)
        self.assertIn('PAPER-кандидатов',msg)
        self.assertIn('будущей свече',msg)

    def test_one_message_and_bounded_length(self):
        alerts=[example('ALT'+str(i),time=1800000000000+i) for i in range(20)]
        a=prepare(alerts)
        self.assertIn('20 новых',a[1])
        self.assertEqual(a[1].count('\n•'),8)
        self.assertIn('Ещё 12',a[1])
        self.assertEqual(a,prepare(alerts))

    def test_empty_is_silent(self):
        self.assertIsNone(prepare([]))
