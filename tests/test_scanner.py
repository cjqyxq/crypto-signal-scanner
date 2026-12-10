"""Tests for candle validation, experimental pattern, paper risk, and crash event."""
import unittest
import scanner


def bar(t, o=100.0, h=101.0, l=99.0, c=100.0, v=100.0):
    return {'t': t, 'o':o, 'h':h, 'l':l, 'c':c, 'v':v}


class SignalTests(unittest.TestCase):
    def test_bar_close_is_required(self):
        step = scanner.FRAMES['1h']
        rows = [bar(i*step) for i in range(70)]
        result = scanner.validate(rows, '1h', now_ms=69*step+2000, minimum=60)
        self.assertEqual(len(result), 69)

    def test_missing_bar_is_rejected(self):
        step = scanner.FRAMES['1h']
        rows = [bar(i*step) for i in range(70) if i != 20]
        with self.assertRaisesRegex(ValueError, 'gap'):
            scanner.validate(rows, '1h', now_ms=70*step+2000)

    def test_no_live_size_for_watch(self):
        self.assertIsNone(scanner.paper_position(100.0, None, 'WATCH'))

    def test_hypothetical_sizing_is_bounded_by_risk(self):
        p = scanner.paper_position(100.0, 102.0, 'SHORT')
        self.assertAlmostEqual(p['paper_risk_budget_usdt'], 1.825)
        self.assertAlmostEqual(p['nominal_usdt'] / 5, p['margin_5x_usdt'], delta=0.02)
        self.assertGreater(p['margin_5x_usdt'], p['margin_10x_usdt'])

    def test_experimental_flag_detects_breakdown(self):
        rows = [bar(i*14_400_000) for i in range(82)]
        rows.extend([
            bar(82*14_400_000, 100, 100.2, 96.5, 97),
            bar(83*14_400_000, 97, 97.3, 93.5, 94),
            bar(84*14_400_000, 94, 94.2, 90.5, 91),
            bar(85*14_400_000, 91, 91.1, 87.5, 88),
            bar(86*14_400_000, 88, 89.1, 87.7, 88.5),
            bar(87*14_400_000, 88.5, 89.2, 87.7, 88.6),
            bar(88*14_400_000, 88.6, 89.1, 87.5, 88.4),
            bar(89*14_400_000, 88.4, 88.6, 85.7, 86, 400),
        ])
        flag = scanner.flag_short_proxy(rows)
        self.assertIsNotNone(flag)
        self.assertGreater(flag['stop'], rows[-1]['c'])
        self.assertLess(flag['take'], rows[-1]['c'])
        self.assertEqual(flag['flag_bars'], 3)
        self.assertTrue(any(s['strategy']=='FLAG_SHORT_4H_PROXY' for s in scanner.signal('BTC','4h',rows)))

    def test_flag_is_not_created_without_breakout(self):
        rows = [bar(i*14_400_000) for i in range(90)]
        self.assertIsNone(scanner.flag_short_proxy(rows))


    @unittest.skip('claude_flag.py нет в публичной версии')
    def test_archived_claude_flag_restoration(self):
        from claude_flag import latest_signal
        step = scanner.FRAMES['4h']
        rows = [bar(i*step) for i in range(82)]
        rows.extend([
            bar(82*step, 100, 100.2, 96.5, 97),
            bar(83*step, 97, 97.3, 93.5, 94),
            bar(84*step, 94, 94.2, 90.5, 91),
            bar(85*step, 91, 91.1, 87.5, 88),
            bar(86*step, 88, 89.1, 87.7, 88.5),
            bar(87*step, 88.5, 89.2, 87.7, 88.6),
            bar(88*step, 88.6, 89.1, 87.5, 88.4),
            bar(89*step, 88.4, 88.6, 85.7, 86, 400),
        ])
        sig = latest_signal(rows)
        self.assertIsNotNone(sig)
        self.assertEqual(sig['flag_bars'], 3)
        self.assertGreater(sig['stop'], rows[-1]['c'])
        self.assertLess(sig['take'], rows[-1]['c'])
        actual = scanner.signal('BTC', '4h', rows)
        claude = [h for h in actual if h['strategy'] == 'CLAUDE_SHORT_4H_RESTORED']
        self.assertEqual(len(claude), 1)
        self.assertEqual(claude[0]['signal_type'], 'PAPER_RECONSTRUCTED')
        self.assertFalse(any(h['strategy'] == 'CLAUDE_SHORT_4H_RESTORED'
                             for h in scanner.signal('SOL', '4h', rows)))

    @unittest.skip('claude_flag.py нет в публичной версии')
    def test_archived_claude_no_false_breakout(self):
        from claude_flag import latest_signal
        step = scanner.FRAMES['4h']
        rows = [bar(i*step) for i in range(90)]
        self.assertIsNone(latest_signal(rows))


    def test_cmc_rank_must_be_point_in_time_fresh(self):
        from frozen_signals import cmc_eligible
        rank = {'known_after_ms':1794268800000,'ranks':{'SOL':7,'TRX':8}}
        self.assertTrue(cmc_eligible('SOL',1794268800000+3600000,rank))
        self.assertFalse(cmc_eligible('SOL',1794268800000+11*86400000,rank))
        self.assertFalse(cmc_eligible('BTC',1794268800000+3600000,rank))

    def test_frozen_reversal_uses_prior_10day_bear_and_btc_bull(self):
        from frozen_signals import reversal_long_4h, reversal_at
        step=scanner.FRAMES['4h']
        bearish=[]
        bullish_btc=[]
        for i in range(500):
            close=400-.2*i if i<499 else 370.
            bearish.append(bar(i*step,close,close+.1,close-.1,close,500 if i==499 else 100))
            up=100+.1*i
            bullish_btc.append(bar(i*step,up,up+.1,up-.1,up,100))
        sig = reversal_at(bearish,bullish_btc,499)
        self.assertIsNotNone(sig)
        self.assertLess(sig['stop'],bearish[-1]['c'])
        self.assertGreater(sig['take'],bearish[-1]['c'])
        self.assertIsNotNone(reversal_long_4h(bearish,bullish_btc))
        self.assertIsNone(reversal_long_4h(bearish,bearish))

    def test_kaskad_refuses_missing_market(self):
        from frozen_signals import kaskad_short_1h
        rank={'known_after_ms':1794268800000,'ranks':{'SOL':7}}
        self.assertIsNone(kaskad_short_1h({},rank))


    def test_crash_watch_50pct_15m(self):
        from crash_watch import crash_watch_events
        step=scanner.FRAMES['15m']
        rows=[bar(i*step) for i in range(300)]
        self.assertEqual(crash_watch_events(rows,'15m'), [])
        rows[-1]=bar(299*step,100.,100.,49.,49.,400.)
        w=crash_watch_events(rows,'15m')
        self.assertEqual(len(w),1)
        self.assertEqual(w[0]['threshold_crossed_pct'],50)
        self.assertEqual(w[0]['signal'],'WATCH_ONLY_NOT_SHORT')
        self.assertTrue({4,24,72}.issubset(
            {item['hours'] for item in w[0]['windows']}))

    def test_crash_watch_not_generated_for_stable_price(self):
        from crash_watch import crash_watch_events
        step=scanner.FRAMES['30m']
        rows=[bar(i*step) for i in range(220)]
        self.assertEqual(crash_watch_events(rows,'30m'),[])


    def test_crash_watch_5pct_1h(self):
        from crash_watch import crash_watch_events
        step=scanner.FRAMES['1h']
        rows=[bar(i*step) for i in range(100)]
        rows[-1]=bar(99*step,100.,100.,94.,94.,400.)
        hits=crash_watch_events(rows,'1h')
        self.assertEqual(len(hits),1)
        self.assertEqual(hits[0]['threshold_crossed_pct'],5)
        self.assertEqual(hits[0]['signal'],'WATCH_ONLY_NOT_SHORT')

    def test_OP_10percent_72h_paper_candidate(self):
        from crash_paper import latest_candidate
        step=scanner.FRAMES['1h']
        rows=[bar(i*step) for i in range(300)]
        rows[297]=bar(297*step,100.,100.,88.,89.)
        rows[298]=bar(298*step,90.,91.,88.,89.)
        rows[299]=bar(299*step,89.,90.,86.,87.,400.)
        p=latest_candidate('OP',rows)
        self.assertIsNotNone(p)
        self.assertEqual(p['strategy'],'OP_CRASH10_72H_SHORT_PAPER')
        self.assertGreater(p['stop'],p['close'])
        self.assertLess(p['take'],p['close'])
        hits=scanner.signal('OP','1h',rows)
        self.assertTrue(any(x['signal_type']=='PAPER_RESEARCH_NOT_LIVE'
            and x['strategy']==p['strategy'] for x in hits))

    def test_AAVE_5percent_72h_paper_candidate(self):
        from crash_paper import latest_candidate
        step=scanner.FRAMES['1h']
        rows=[bar(i*step) for i in range(300)]
        rows[298]=bar(298*step,100.,100.,93.,94.)
        rows[299]=bar(299*step,96.,103.,96.,102.,400.)
        p=latest_candidate('AAVE',rows)
        self.assertIsNotNone(p)
        self.assertEqual(p['side'],'LONG')
        self.assertLess(p['stop'],p['close'])
        self.assertGreater(p['take'],p['close'])
        self.assertIsNone(latest_candidate('OP',rows))


    def test_watch_alert_one_per_coin_and_real_line_breaks(self):
        from crash_watch import prepare_crash_notifications
        ts=1_794_830_000_000
        event={'threshold_crossed_pct':10,
               'windows':[{'hours':4,'threshold_pct':10}],
               'volume_ratio':2.68, 'close':0.009808,
               'bar_close_ms':ts}
        observations={'SKR':[('15m',event),('30m',event),('1h',event),('4h',event)]}
        alerts=prepare_crash_notifications(observations,{'notified':{}},ts)
        self.assertEqual(len(alerts),1)
        key,msg=alerts[0]
        self.assertIn('SKRUSDT',msg)
        self.assertIn('15м, 30м, 1ч, 4ч',msg)
        self.assertIn('\n',msg)
        self.assertNotIn('\\n',msg)
        self.assertIn('Только WATCH',msg)
        self.assertEqual(key.split(':')[1],'SKR')

    def test_watch_alert_six_hour_cooldown_and_escalation(self):
        from crash_watch import prepare_crash_notifications, ALERT_COOLDOWN_MS
        ts=1_794_830_000_000
        def make(level):
            return {'SKR':[('1h', {'threshold_crossed_pct':level,
                          'windows':[{'hours':4,'threshold_pct':level}],
                          'volume_ratio':1.1, 'close':.009,
                          'bar_close_ms':ts})]}
        state={'notified':{},'crash_alerts':{'SKR':{'level':10,'at_ms':ts}}}
        self.assertEqual(prepare_crash_notifications(make(10),state,ts+100),[])
        self.assertEqual(len(prepare_crash_notifications(make(15),state,ts+100)),1)
        self.assertEqual(len(prepare_crash_notifications(make(10),state,ts+ALERT_COOLDOWN_MS)),1)
        old={'notified':{'SKR:4h:CRASH_WATCH:12345':ts}}
        self.assertEqual(prepare_crash_notifications(make(10),old,ts+100),[])


    def test_paper_journal_next_bar_fill_and_idempotence(self):
        from paper_journal import register, advance, summary
        step=scanner.FRAMES['1h']
        T=1_800_000_000_000
        journal={'schema_version':1,'trades':[]}
        c={'symbol':'OP','frame':'1h','source':'BingX',
           'strategy':'OP_CRASH10_72H_SHORT_PAPER','side':'SHORT',
           'signal_open_ms':T,'reference_close':100.0,'stop':105.0,'take':90.0}
        self.assertTrue(register(journal,c))
        self.assertFalse(register(journal,c))
        advance(journal,{('OP','1h'):[bar(T,100,101,99,100)]})
        self.assertEqual(journal['trades'][0]['status'],'pending')
        next_bar=bar(T+step,100,101,98,99)
        advance(journal,{('OP','1h'):[next_bar]})
        self.assertEqual(journal['trades'][0]['status'],'open')
        self.assertEqual(journal['trades'][0]['entry_ms'],T+step)
        self.assertEqual(journal['trades'][0]['bars_held'],1)
        self.assertEqual(summary(journal)['OP_CRASH10_72H_SHORT_PAPER']['registered'],1)

    def test_paper_journal_stop_first_even_when_take_touched(self):
        from paper_journal import register, advance, summary
        step=scanner.FRAMES['1h'];T=1_800_000_000_000
        j={'trades':[]}
        c={'symbol':'OP','frame':'1h','source':'BingX',
           'strategy':'OP_CRASH10_72H_SHORT_PAPER','side':'SHORT',
           'signal_open_ms':T,'reference_close':100.,'stop':105.,'take':90.}
        self.assertTrue(register(j,c))
        bars=[bar(T+step,100,101,98,99),
              bar(T+2*step,99,106,89,94)]
        advance(j,{('OP','1h'):bars})
        t=j['trades'][0]
        self.assertEqual(t['status'],'closed')
        self.assertEqual(t['reason'],'both_stop_first')
        self.assertLess(t['net_r'],0)
        self.assertEqual(t['bars_held'],2)
        self.assertEqual(summary(j)['OP_CRASH10_72H_SHORT_PAPER']['closed'],1)
        old=t['net_r']
        advance(j,{('OP','1h'):bars})
        self.assertEqual(j['trades'][0]['net_r'],old)

    def test_paper_journal_no_proxy_and_missing_bar_fails_closed(self):
        from paper_journal import register, advance
        step=scanner.FRAMES['4h'];T=1_800_000_000_000
        # Use on-grid UTC 4h open, no synthetic gap fills.
        T-=T%step
        j={'trades':[]}
        c={'symbol':'BTC','frame':'4h','source':'Binance',
           'strategy':'CLAUDE_SHORT_4H_RESTORED','side':'SHORT',
           'signal_open_ms':T,'reference_close':100.,'stop':105.,'take':90.}
        self.assertFalse(register(j,c))
        c['source']='BingX'
        self.assertTrue(register(j,c))
        advance(j,{('BTC','4h'):[bar(T+2*step)]})
        self.assertEqual(j['trades'][0]['status'],'unverifiable')


    def test_near_trap_is_fresh_drop_only_and_paper_only(self):
        from trap_paper import candidate, register, STRATEGY
        step=scanner.FRAMES['1h']
        bars=[bar(i*step) for i in range(270)]
        self.assertIsNone(candidate('NEAR',bars))
        bars[-1]=bar(269*step,100,100.2,88.0,89.0)
        sig=candidate('NEAR',bars)
        self.assertIsNotNone(sig)
        self.assertEqual(sig['strategy'],STRATEGY)
        self.assertAlmostEqual(sig['close_72h_drop_pct'],11.0,places=2)
        self.assertLess(sig['stop'],sig['limit'])
        self.assertGreater(sig['take'],sig['limit'])
        self.assertIsNone(candidate('OP',bars))
        log={'trades':[]}
        self.assertTrue(register(log,sig))
        self.assertFalse(register(log,sig))
        bad=dict(sig,source='Bitget')
        self.assertFalse(register({'trades':[]},bad))

    def test_near_trap_limit_fill_then_stop_first(self):
        from trap_paper import candidate,register,advance,summary
        step=scanner.FRAMES['1h']
        bars=[bar(i*step) for i in range(270)]
        bars[-1]=bar(269*step,100,100.2,88,89)
        sig=candidate('NEAR',bars)
        log={'trades':[]}
        self.assertTrue(register(log,sig))
        limit,stop,take=sig['limit'],sig['stop'],sig['take']
        filled=bar(270*step,limit+.5,limit+1,limit-.2,limit)
        advance(log,{('NEAR','1h'):[filled]})
        self.assertEqual(log['trades'][0]['status'],'open')
        both=bar(271*step,limit, take+.5,stop-.5,limit)
        advance(log,{('NEAR','1h'):[filled,both]})
        tr=log['trades'][0]
        self.assertEqual(tr['status'],'closed')
        self.assertEqual(tr['reason'],'both_stop_first')
        self.assertLess(tr['net_r'],0)
        self.assertEqual(summary(log)['closed'],1)

    def test_near_trap_unfilled_expires_in_three_completed_bars(self):
        from trap_paper import candidate,register,advance
        step=scanner.FRAMES['1h']
        bars=[bar(i*step) for i in range(270)]
        bars[-1]=bar(269*step,100,101,88,89)
        sig=candidate('NEAR',bars)
        log={'trades':[]}
        register(log,sig)
        fresh=[bar((270+i)*step,90,91,89,90) for i in range(3)]
        advance(log,{('NEAR','1h'):fresh})
        self.assertEqual(log['trades'][0]['status'],'expired')
        self.assertEqual(log['trades'][0]['pending_bars'],3)
        self.assertIsNone(log['trades'][0]['entry'])


    def test_execution_orderbook_spread_and_depth(self):
        from market_quality import summarize_depth, near_quality_gate
        ms=1_800_000_000_000
        data={'bids':[['99.99','20'],['99.98','50']],
              'asks':[['100.01','20'],['100.02','50']]}
        b=summarize_depth(data,ms)
        self.assertAlmostEqual(b['spread_bps'],2.0,places=3)
        self.assertGreater(b['bid_depth_within_0_5pct_usdt'],250)
        self.assertAlmostEqual(b['buy_sweep_cost_bps'],1.,places=3)
        self.assertAlmostEqual(b['sell_sweep_cost_bps'],1.,places=3)
        self.assertEqual(near_quality_gate(dict(b,status='OK')),
                         'SNAPSHOT_PASS_NOT_FILL_PROOF')
        self.assertEqual(b['sampling'],'snapshot_only_not_a_maker_fill_probability')

    def test_execution_orderbook_rejects_bad_and_thin(self):
        from market_quality import summarize_depth, near_quality_gate
        ms=1_800_000_000_000
        with self.assertRaisesRegex(ValueError,'crossed'):
            summarize_depth({'bids':[['100','1']],'asks':[['99','1']]},ms)
        with self.assertRaisesRegex(ValueError,'stale'):
            summarize_depth({'bids':[['99','1']],'asks':[['101','1']],
                             'T':ms-600_000},ms)
        x=summarize_depth({'bids':[['99.99','.1']],
                           'asks':[['100.01','.1']]},ms)
        self.assertIsNone(x['buy_sweep_cost_bps'])
        self.assertEqual(near_quality_gate(dict(x,status='OK')),'DEPTH_TOO_THIN')
        self.assertEqual(near_quality_gate({'status':'UNVERIFIED'}),'UNVERIFIED')

    def test_execution_book_sample_errors_and_history_dedup(self):
        from market_quality import sample,update_history,summary
        ms=1_800_000_000_000
        def fake(url,params):
            self.assertIn('depth',url)
            self.assertEqual(params['symbol'],'NEAR-USDT')
            return {'code':0,'data':{
                'bids':[['100','5']], 'asks':[['100.1','5']]}}
        x=sample('NEAR',fake,ms)
        self.assertEqual(x['status'],'OK')
        self.assertEqual(x['source'],'BingX')
        hist=update_history({'snapshots':[]},{'NEAR':x},ms)
        hist=update_history(hist,{'NEAR':x},ms)
        self.assertEqual(len(hist['snapshots']),1)
        self.assertEqual(summary(hist)['NEAR']['valid_samples'],1)
        bad=sample('NEAR',lambda *args: {'code':100410},ms)
        self.assertEqual(bad['status'],'UNVERIFIED')

    def test_trap_limit_fill_is_only_theoretical_touch(self):
        from trap_paper import candidate,register,advance,summary
        step=scanner.FRAMES['1h']
        rows=[bar(i*step) for i in range(270)]
        rows[-1]=bar(269*step,100,100.2,88.0,89.0)
        setup=candidate('NEAR',rows)
        setup['book_quality_at_signal']='UNVERIFIED'
        j={'trades':[]}
        register(j,setup)
        b=bar(270*step,setup['limit']+.1,setup['limit']+.2,
              setup['limit']-.2*setup['atr14'],setup['limit'])
        advance(j,{('NEAR','1h'):[b]})
        tr=j['trades'][0]
        self.assertEqual(tr['fill_evidence'],'OHLC_TOUCH_NOT_LIVE_FILL')
        self.assertTrue(tr['deep_cross_0_1atr'])
        self.assertIsNone(summary(j)['estimated_actual_fill_probability'])


    def test_near_execution_audit_links_book_snapshots_and_stress(self):
        from execution_audit import audit_traps, summary
        from trap_paper import STRATEGY
        T=1_800_000_000_000
        H=scanner.FRAMES['1h']
        trade={'symbol':'NEAR','strategy':STRATEGY,'status':'closed',
               'signal_open_ms':T,'entry_ms':T+H,'limit':100.,
               'stop':95.,'take':107.5,'exit_raw_price':107.5,
               'fill_evidence':'OHLC_TOUCH_NOT_LIVE_FILL'}
        j={'trades':[trade]}
        books={'snapshots':[{
            'symbol':'NEAR','status':'OK','observed_ms':T+H+60_000,
            'spread_bps':6.0,'best_ask':99.99,
            'bid_depth_within_0_5pct_usdt':100000.,
            'ask_depth_within_0_5pct_usdt':200000.}]}
        audit_traps(j,books,T+2*H)
        self.assertEqual(trade['quality_audit_signal_book']['status'],
                         'OBSERVED_AFTER_CLOSE')
        self.assertEqual(trade['quality_audit_touch_hour']['book_samples'],1)
        self.assertTrue(trade['quality_audit_limit_window']
                        ['best_ask_crossed_limit_observed'])
        result=summary(j)
        self.assertEqual(result['hourly_ohlc_model_touches'],1)
        self.assertEqual(result['ask_below_limit_seen_in_book'],1)
        self.assertGreater(result['scenario_r_total']['5'],
                           result['scenario_r_total']['20'])
        self.assertGreater(result['scenario_r_total']['20'],
                           result['scenario_r_total']['50'])
        self.assertEqual(result['real_maker_fill_probability'],'UNKNOWN')

    def test_near_execution_audit_missing_book_does_not_fake_fill(self):
        from execution_audit import audit_traps, summary
        T=1_800_000_000_000
        trade={'status':'pending','signal_open_ms':T,'limit':100.,'stop':95.}
        log={'trades':[trade]}
        audit_traps(log,{'snapshots':[]},T+2*3600000)
        self.assertEqual(trade['quality_audit_signal_book']['status'],
                         'MISSING_SNAPSHOT')
        self.assertEqual(trade['quality_audit_limit_window']['snapshot_count'],0)
        self.assertFalse(trade['quality_audit_limit_window']
                         ['best_ask_crossed_limit_observed'])
        self.assertEqual(summary(log)['with_book_snapshot_after_signal'],0)
        self.assertIsNone(trade['maker_fill_probability'])

    def test_near_trap_corrects_old_display_percent_only(self):
        from trap_paper import advance
        j={'trades':[{'close_72h_drop_pct':111.27,'status':'pending',
                      'limit':3.078325,'stop':3.024651,
                      'take':3.158837,'signal_open_ms':1_794_830_400_000}]}
        before=(j['trades'][0]['limit'],j['trades'][0]['stop'],
                j['trades'][0]['take'])
        advance(j,{})
        self.assertEqual(j['trades'][0]['close_72h_drop_pct'],11.27)
        self.assertEqual((j['trades'][0]['limit'],j['trades'][0]['stop'],
                          j['trades'][0]['take']),before)


    def _top_rows(self, direction=0):
        from top_trader_paper import STEP
        T=1_800_000_000_000//STEP*STEP
        bars=[]
        for i in range(500):
            c=100+(i*.1*direction)
            bars.append(bar(T-(499-i)*STEP,c,c+1,c-1,c,100))
        return bars

    def test_top_four_models_turtle_short_only_in_bear(self):
        from top_trader_paper import candidates,btc_regime,STEP
        btc=self._top_rows(-1)
        self.assertEqual(btc_regime(btc),-1)
        rows=self._top_rows()
        rows[-1]=bar(rows[-1]['t'],99,100,84,85,400)
        now=rows[-1]['t']+STEP+120_000
        setups=candidates('TEST',rows,btc,now)
        models=[z['strategy'] for z in setups]
        self.assertIn('TURTLE_SHORT_4H_55D_BEAR',models)
        self.assertNotIn('TURTLE_LONG_4H_20D_BULL',models)
        self.assertFalse(candidates('TEST',rows,self._top_rows(1),now))
        self.assertFalse(candidates('TEST',rows,btc,now+STEP))

    def test_top_four_models_turtle_long_only_in_bull(self):
        from top_trader_paper import candidates,btc_regime,STEP
        btc=self._top_rows(1)
        self.assertEqual(btc_regime(btc),1)
        rows=self._top_rows()
        rows[-1]=bar(rows[-1]['t'],100,120,99,115,400)
        now=rows[-1]['t']+STEP+120_000
        setups=candidates('TEST',rows,btc,now)
        ids=[z['strategy'] for z in setups]
        self.assertIn('TURTLE_LONG_4H_20D_BULL',ids)
        self.assertNotIn('TURTLE_SHORT_4H_55D_BEAR',ids)

    def test_top_four_models_retest_long_btc_bull(self):
        from top_trader_paper import candidates,STEP
        rows=self._top_rows()
        rows[-2]=bar(rows[-2]['t'],100,111,99,110,400)
        rows[-1]=bar(rows[-1]['t'],102,111.5,100.8,109,250)
        now=rows[-1]['t']+STEP+120_000
        sig=candidates('TEST',rows,self._top_rows(1),now)
        matches=[z for z in sig if z['strategy']=='RETEST_LONG_4H_36_BULL']
        self.assertEqual(len(matches),1)
        self.assertLess(matches[0]['stop'],rows[-1]['c'])
        self.assertNotIn('RETEST_LONG_4H_36_BULL',
                         [z['strategy'] for z in candidates(
                             'TEST',rows,self._top_rows(-1),now)])

    def test_top_four_models_sweep_short_btc_bear(self):
        from top_trader_paper import candidates,STEP
        rows=self._top_rows()
        rows[-1]=bar(rows[-1]['t'],102,103,99,100,250)
        now=rows[-1]['t']+STEP+120_000
        sig=candidates('TEST',rows,self._top_rows(-1),now)
        matches=[z for z in sig if z['strategy']=='SWEEP_SHORT_4H_36_BEAR']
        self.assertEqual(len(matches),1)
        self.assertGreater(matches[0]['stop'],rows[-1]['c'])

    def test_top_trade_next_open_stop_first_and_no_duplicates(self):
        from top_trader_paper import candidates,register,advance,summary,STEP
        rows=self._top_rows()
        rows[-1]=bar(rows[-1]['t'],99,100,84,85,400)
        signal=candidates('TEST',rows,self._top_rows(-1),
                          rows[-1]['t']+STEP+120_000)
        turtle=next(z for z in signal
                    if z['strategy']=='TURTLE_SHORT_4H_55D_BEAR')
        j={'trades':[]}
        self.assertTrue(register(j,turtle))
        self.assertFalse(register(j,turtle))
        advance(j,{('TEST','4h'):rows})
        self.assertEqual(j['trades'][0]['status'],'pending_entry')
        nextbar=bar(rows[-1]['t']+STEP,85,100,80,89,300)
        advance(j,{('TEST','4h'):rows[1:]+[nextbar]})
        t=j['trades'][0]
        self.assertEqual(t['status'],'closed')
        self.assertEqual(t['reason'],'stop')
        self.assertEqual(t['entry_ref'],85)
        self.assertLess(t['net_r_20bp'],t['net_r'])
        self.assertLess(t['net_r_50bp'],t['net_r_20bp'])
        self.assertEqual(summary(j)['TURTLE_SHORT_4H_55D_BEAR']['closed'],1)
        self.assertFalse(t['real_order'])

    def test_top_trade_invalid_gap_and_limit_30(self):
        from top_trader_paper import candidates,register,advance,STEP
        rows=self._top_rows()
        rows[-1]=bar(rows[-1]['t'],99,100,84,85,400)
        candidate=next(z for z in candidates('TEST',rows,self._top_rows(-1),
                 rows[-1]['t']+STEP+120_000)
                 if z['strategy']=='TURTLE_SHORT_4H_55D_BEAR')
        j={'trades':[]}
        self.assertTrue(register(j,candidate))
        advance(j,{('TEST','4h'):[bar(rows[-1]['t']+2*STEP)]})
        self.assertEqual(j['trades'][0]['status'],'unverifiable')
        # 30 closed per model is a stopping gate, no LIVE promotion.
        filled=[]
        for i in range(30):
            filled.append({**candidate,'id':'finished'+str(i),'status':'closed'})
        filled.append({**candidate,'id':'newcandidate','status':'invalid'})
        self.assertFalse(register({'trades':filled},candidate))


    def test_top_thirty_positive_is_review_not_live(self):
        from top_trader_paper import summary
        model='TURTLE_SHORT_4H_55D_BEAR'
        rows=[{'strategy':model,'status':'closed','exit_ms':i,
               'net_r':.5,'net_r_20bp':.3,'net_r_50bp':.1}
              for i in range(30)]
        score=summary({'trades':rows})[model]
        self.assertEqual(score['closed'],30)
        self.assertEqual(score['review_gate'],
                         'REVIEW_REQUIRED_POSITIVE_NOT_LIVE')
        self.assertFalse(score['live_trading_enabled'])

    def test_top_thirty_failed_stress_is_not_promoted(self):
        from top_trader_paper import summary
        model='TURTLE_SHORT_4H_55D_BEAR'
        rows=[{'strategy':model,'status':'closed','exit_ms':i,
               'net_r':.5,'net_r_20bp':.2,'net_r_50bp':-.1}
              for i in range(30)]
        score=summary({'trades':rows})[model]
        self.assertEqual(score['review_gate'],
                         'REVIEW_REQUIRED_NO_STRESS_EDGE')
        self.assertFalse(score['live_trading_enabled'])
        self.assertEqual(summary({'trades':rows[:29]})[model]
                         ['review_gate'],'COLLECTING')


if __name__ == '__main__':
    unittest.main()
