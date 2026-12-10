"""t46: сводка по счёту (account_report) и кандидаты paper -> live в понедельничной сводке."""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import account_report as ar
import public_signals as ps

NOW = 1_800_000_000_000
DAY = 86_400_000
H = 3_600_000
ROOT = Path(__file__).resolve().parent.parent


class ReportTextTests(unittest.TestCase):
    def pos(self, **kw):
        d = {'sym': 'ETH', 'side': 'LONG', 'qty': 0.5, 'entry': 3000.0, 'mark': 3050.0, 'upnl': 25.0, 'lev': 5.0, 'liq': 2400.0}
        d.update(kw)
        return d

    def tr(self, **kw):
        d = {'sym': 'BTC', 'side': 'SHORT', 'qty': 0.01, 'entry': 60000.0, 'exit': 59000.0, 'pnl': 9.8, 'closed': True,
             'exit_t': NOW - 2 * DAY, 'model': 'M1'}
        d.update(kw)
        return d

    def test_full_report(self):
        txt = ar.build_text((1000.0, 800.0), [self.pos()], [self.tr(), self.tr(sym='SOL', pnl=-4.0, model=None, exit_t=NOW - DAY)], NOW)
        self.assertTrue(txt.startswith('💼 Счёт BingX (read-only)'))
        self.assertIn('эквити $1000.00 · доступно $800.00', txt)
        self.assertIn('Нереализованный PnL: +$25.00', txt)
        self.assertIn('ETH LONG · 0.5 монет · вход 3000 · маркировка 3050 · uPnL +$25.00 · 5× · ликвидация ≈ 2400', txt)
        self.assertIn('МСК', txt)
        self.assertIn('сигнал M1', txt)
        self.assertIn('· ручная', txt)
        self.assertIn('Итог за 7 дн.: +$5.80 · прибыльных 1 из 2', txt)

    def test_empty_and_unavailable(self):
        txt = ar.build_text(None, [], [], NOW)
        self.assertIn('Открытых позиций нет', txt)
        self.assertIn('Закрытых сделок за 7 дн. нет', txt)
        self.assertIn('Баланс: недоступен', txt)
        txt = ar.build_text(None, None, None, NOW, parts={'positions': 'http_401'})
        self.assertIn('Позиции: недоступны', txt)
        self.assertIn('Не получено: positions (http_401)', txt)

    def test_msk_time(self):
        # 2027-01-15T00:30:00Z = 03:30 МСК
        import datetime as dt
        ms = int(dt.datetime(2027, 1, 15, 0, 30, tzinfo=dt.timezone.utc).timestamp() * 1000)
        self.assertEqual(ar.msk(ms), '15.01 03:30')

    def test_old_trades_excluded(self):
        txt = ar.build_text((1.0, 1.0), [], [self.tr(exit_t=NOW - 8 * DAY)], NOW)
        self.assertIn('Закрытых сделок за 7 дн. нет', txt)

    def test_parsers(self):
        self.assertEqual(ar.balance_info({'balance': {'asset': 'USDT', 'equity': '123.4', 'availableMargin': '100'}}), (123.4, 100.0))
        p = ar.positions_info([{'symbol': 'BTC-USDT', 'positionAmt': '-0.2', 'positionSide': 'SHORT', 'avgPrice': '60000',
                                'markPrice': '60100', 'unrealizedProfit': '-20', 'leverage': '10', 'liquidationPrice': '65000'}])
        self.assertEqual((p[0]['sym'], p[0]['side'], p[0]['qty'], p[0]['lev'], p[0]['liq']), ('BTC', 'SHORT', 0.2, 10.0, 65000.0))
        self.assertEqual(ar.positions_info([{'symbol': 'BTC-USDT', 'positionAmt': '0'}]), [])


class MainPrivacyTests(unittest.TestCase):
    def run_main(self, snap, tg_ok=True):
        from unittest import mock
        sent = []

        def fake_urlopen(req, timeout=0):
            sent.append(req.data)
            class R:
                def __enter__(s): return s
                def __exit__(s, *a): return False
                def read(s): return json.dumps({'ok': tg_ok}).encode()
            return R()
        with mock.patch.object(ar.bingx_account, 'snapshot', return_value=snap), \
                mock.patch('urllib.request.urlopen', fake_urlopen), \
                mock.patch.dict('os.environ', {'TELEGRAM_BOT_TOKEN': 'tok', 'TELEGRAM_CHAT_ID': 'chat'}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = ar.main()
        return rc, buf.getvalue(), sent

    def snap(self, ok=True):
        return {'ok': ok, 'reason': None if ok else 'balance: api_100413', 'parts': {'balance': 'ok'},
                'balance_raw': {'balance': {'equity': '777.77', 'availableMargin': '555.55'}},
                'positions_raw': [{'symbol': 'ETH-USDT', 'positionAmt': '0.4', 'avgPrice': '3333', 'unrealizedProfit': '11.1'}],
                'trades': [{'sym': 'BTC', 'side': 'LONG', 'qty': 0.3, 'entry': 111.0, 'exit': 222.0, 'pnl': 44.4,
                            'closed': True, 'exit_t': NOW}]}

    def test_sent_and_log_has_no_account_values(self):
        rc, out, sent = self.run_main(self.snap())
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), 'account_report: sent')
        self.assertEqual(len(sent), 1)
        for bad in ('777.77', '555.55', '3333', '11.1', '44.4', '111.0'):
            self.assertNotIn(bad, out)
        self.assertIn(b'777.77', sent[0])                         # в Telegram — есть

    def test_account_unavailable(self):
        rc, out, sent = self.run_main(self.snap(ok=False))
        self.assertEqual(rc, 1)
        self.assertEqual(sent, [])
        self.assertIn('account_report: error (balance: api_100413)', out)

    def test_telegram_rejected(self):
        rc, out, _ = self.run_main(self.snap(), tg_ok=False)
        self.assertEqual(rc, 1)
        self.assertIn('telegram_not_ok', out)


class WorkflowTests(unittest.TestCase):
    def test_workflow_inputs_and_conditions(self):
        t = (ROOT / '.github/workflows/skan.yml').read_text(encoding='utf-8')
        self.assertIn('account_report:', t)
        self.assertIn('type: boolean', t)
        self.assertIn('default: false', t)
        self.assertNotIn('schedule:', t)   # расписание GitHub отключено пользователем (bfdec24); запуски — внешний cron-job.org
        self.assertIn('python account_report.py', t)
        self.assertIn("if: ${{ github.event_name == 'workflow_dispatch' && inputs.account_report }}", t)
        self.assertEqual(t.count("if: ${{ !(github.event_name == 'workflow_dispatch' && inputs.account_report) }}"), 2)   # scan + save state


# ---------------- promotion ----------------
def paper(model, rs, first_days_ago, now=NOW):
    out = {}
    for i, r in enumerate(rs):
        ts = now - first_days_ago * DAY + i * 1000
        out[f'{model}:{i}'] = {'strategy': model, 'ts': ts, 'status': 'closed', 'r': r}
    return out


class PromotionTests(unittest.TestCase):
    S = dict(ps.DEFAULTS, paper_only_models=['P_READY', 'P_NEAR', 'P_LOWPF', 'P_SHORT_HIST', 'LIVE_X'], active_models=['LIVE_X'])

    def cands(self, papers, s=None):
        p = {}
        for x in papers:
            p.update(x)
        return ps.promotion_candidates({'paper': p}, NOW, s or self.S)

    def test_ready_requires_pf_n_and_days(self):
        c = self.cands([paper('P_READY', [1.0] * 15 + [-0.5] * 10, 20)])            # PF 3.0, n=25, 20 дн.
        self.assertEqual([r['model'] for r in c['ready']], ['P_READY'])
        self.assertEqual(c['ready'][0]['n'], 25)
        self.assertAlmostEqual(c['ready'][0]['pf'], 3.0)

    def test_near_when_n_15_to_24(self):
        c = self.cands([paper('P_NEAR', [1.0] * 12 + [-0.5] * 6, 20)])              # n=18
        self.assertEqual(c['ready'], [])
        self.assertEqual([r['model'] for r in c['near']], ['P_NEAR'])
        self.assertEqual(c['near'][0]['why'], 'мало сделок')

    def test_pf_threshold_strict_and_history_short(self):
        c = self.cands([paper('P_LOWPF', [1.0] * 13 + [-1.0] * 12, 30)])            # PF 1.08
        self.assertEqual((c['ready'], c['near']), ([], []))
        c = self.cands([paper('P_SHORT_HIST', [1.0] * 20 + [-0.5] * 8, 5)])         # n=28, но 5 дней
        self.assertEqual(c['ready'], [])
        self.assertEqual(c['near'][0]['why'], 'мало истории по времени')

    def test_live_models_not_listed_and_wr_flag(self):
        c = self.cands([paper('LIVE_X', [1.0] * 30, 30), paper('P_READY', [2.0] * 10 + [-0.5] * 15, 30)])   # WR 40%
        names = [r['model'] for r in c['ready'] + c['near']]
        self.assertNotIn('LIVE_X', names)
        self.assertTrue(c['ready'][0]['wr_low'])
        txt = '\n'.join(ps.promotion_lines(c, self.S))
        self.assertIn('⚠️ WR < 45%', txt)
        self.assertIn('WR 40%', txt)

    def test_block_text_and_settings_hint(self):
        c = self.cands([paper('P_READY', [1.0] * 15 + [-0.5] * 10, 20), paper('P_NEAR', [1.0] * 12 + [-0.5] * 6, 20)])
        txt = '\n'.join(ps.promotion_lines(c, self.S))
        self.assertIn('🎓 Кандидаты в реал (только предложение)', txt)
        self.assertIn('active_models', txt)
        self.assertIn('paper_only_models', txt)
        self.assertIn('Почти готовы', txt)
        self.assertEqual(ps.DEFAULTS['promotion']['mode'], 'suggest')
        empty = '\n'.join(ps.promotion_lines({'ready': [], 'near': []}, self.S))
        self.assertIn('Готовых нет', empty)
        self.assertEqual(ps.promotion_lines(None, self.S), [])

    def test_weekly_text_includes_block(self):
        c = self.cands([paper('P_READY', [1.0] * 15 + [-0.5] * 10, 20)])
        txt = ps.weekly_summary_text({'models': {}}, {'promotion': c})
        self.assertIn('🎓 Кандидаты в реал', txt)


if __name__ == '__main__':
    unittest.main()
