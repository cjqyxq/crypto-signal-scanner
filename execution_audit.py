"""Prospective PAPER limit-trap execution audit using public BingX books.

Order-book snapshots can show observed spread/depth and a bid/ask crossing
a hypothetical limit. They CANNOT prove a resting maker order would fill,
its queue priority, or the slippage on a particular exchange order.
"""
HOUR=3_600_000
FEE_RATE=.0005
STRESS_BPS=(5,20,50)
NEAR_BOOK_LIMIT=96


def _near_books(history):
    return sorted([r for r in history.get('snapshots',[])
                   if r.get('symbol')=='NEAR' and r.get('status')=='OK'
                   and isinstance(r.get('observed_ms'),int)],
                  key=lambda r:r['observed_ms'])


def _profit_r(trade,slip_bps):
    if trade.get('status')!='closed':return None
    entry_ref=trade.get('limit')
    raw_exit=trade.get('exit_raw_price')
    if raw_exit is None:
        # All previous model logs were closed with 5bp assumed slippage.
        recorded_exit=trade.get('exit')
        if not isinstance(recorded_exit,(float,int)):
            return None
        raw_exit=recorded_exit/(1-.0005)
    stop=trade.get('stop')
    if any(not isinstance(z,(int,float)) or z<=0
           for z in (entry_ref,raw_exit,stop)):
        return None
    planned_risk=entry_ref-stop
    if planned_risk<=0:return None
    s=slip_bps/10000
    e=entry_ref*(1+s)
    x=raw_exit*(1-s)
    net=(x-e)-FEE_RATE*(e+x)
    return round(net/planned_risk,6)


def audit_traps(log,history,now_ms):
    books=_near_books(history)
    for tr in log.get('trades',[]):
        t=tr.get('signal_open_ms')
        if not isinstance(t,int):continue
        signal_close=t+HOUR
        # Snapshot at 15-minute granularity AFTER the signal bar closed.
        signal=[r for r in books if
                signal_close<=r['observed_ms']<signal_close+15*60*1000]
        signal_book=min(signal,key=lambda r:r['observed_ms']) if signal else None
        tr['quality_audit_signal_book']={
            'status':'OBSERVED_AFTER_CLOSE' if signal_book else 'MISSING_SNAPSHOT',
            'age_after_close_seconds':round((signal_book['observed_ms']-signal_close)/1000,1)
                 if signal_book else None,
            'spread_bps':signal_book.get('spread_bps') if signal_book else None,
            'bid_depth_usdt':signal_book.get('bid_depth_within_0_5pct_usdt')
                 if signal_book else None,
            'ask_depth_usdt':signal_book.get('ask_depth_within_0_5pct_usdt')
                 if signal_book else None,
        }
        # THREE hourly candles after the signal where a buy-limit could fill.
        expiry=signal_close+3*HOUR
        sampled=[r for r in books if
                 signal_close<=r['observed_ms']<min(expiry,now_ms+1)]
        touched=[r for r in sampled if
                 isinstance(r.get('best_ask'),(int,float))
                 and r['best_ask']<=tr['limit']]
        tr['quality_audit_limit_window']={
            'snapshot_count':len(sampled),
            'min_spread_bps':min((r['spread_bps'] for r in sampled),default=None),
            'max_spread_bps':max((r['spread_bps'] for r in sampled),default=None),
            'best_ask_crossed_limit_observed':bool(touched),
            'first_ask_crossing_ms':touched[0]['observed_ms'] if touched else None,
            'interpretation':'BingX snapshot price crossing; maker fill NOT proven',
        }
        filled=tr.get('entry_ms')
        if isinstance(filled,int):
            in_candle=[r for r in sampled if
                       filled<=r['observed_ms']<filled+HOUR]
            tr['quality_audit_touch_hour']={
                'book_samples':len(in_candle),
                'spread_max_bps':max((r['spread_bps'] for r in in_candle),default=None),
                'bid_depth_min_usdt':min(
                    (r['bid_depth_within_0_5pct_usdt'] for r in in_candle),
                    default=None),
                'ask_depth_min_usdt':min(
                    (r['ask_depth_within_0_5pct_usdt'] for r in in_candle),
                    default=None),
                'evidence':'hourly window snapshots, not same-tick fill',
            }
        if tr.get('status')=='closed':
            tr['model_stress_net_r_by_slip_bps_each_side']={
                str(v):_profit_r(tr,v) for v in STRESS_BPS}
        tr['maker_fill_probability']=None
    return log


def summary(log):
    trades=log.get('trades',[])
    closed=[r for r in trades if r.get('status')=='closed']
    series={str(b):[] for b in STRESS_BPS}
    for r in closed:
        for bp in STRESS_BPS:
            val=_profit_r(r,bp)
            if val is not None:series[str(bp)].append(val)
    return {
        'registered':len(trades),
        'closed':len(closed),
        'with_book_snapshot_after_signal':sum(
            tr.get('quality_audit_signal_book',{}).get('status')=='OBSERVED_AFTER_CLOSE'
            for tr in trades),
        'hourly_ohlc_model_touches':sum(
            tr.get('fill_evidence')=='OHLC_TOUCH_NOT_LIVE_FILL' for tr in trades),
        'ask_below_limit_seen_in_book':sum(
            tr.get('quality_audit_limit_window',{}).get(
               'best_ask_crossed_limit_observed',False) for tr in trades),
        'scenario_r_total':{
            k:round(sum(v),4) if len(v)==len(closed) else None
            for k,v in series.items()},
        'scenario_bp_each_side':list(STRESS_BPS),
        'assumed_fee_bps_each_side':5,
        'all_fills':'VIRTUAL_NOT_EXCHANGE_EXECUTIONS',
        'real_maker_fill_probability':'UNKNOWN',
        'history_snapshot_granularity':'best effort about every 15 minutes',
    }
