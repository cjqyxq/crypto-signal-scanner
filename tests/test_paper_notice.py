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
        self.assertIn('真实下单功能已禁用',msg)
        self.assertIn('模拟盘候选',msg)
        self.assertIn('下一根K线',msg)

    def test_one_message_and_bounded_length(self):
        alerts=[example('ALT'+str(i),time=1800000000000+i) for i in range(20)]
        a=prepare(alerts)
        self.assertIn('20 个新的模拟盘候选',a[1])
        self.assertEqual(a[1].count('\n•'),8)
        self.assertIn('另有 12 个',a[1])
        self.assertEqual(a,prepare(alerts))

    def test_empty_is_silent(self):
        self.assertIsNone(prepare([]))
