"""Multi-threshold CRASH WATCH only: no trade recommendation.

Four timeframes 15m/30m/1h/4h and 4h/24h/72h trailing close-to-close
drawdown. Crossings 5%,10%,15%,20%,25%,30%,40%,50% on native closed BingX
perpetual OHLCV only. Backtest of the corresponding scalp/crash models
did not establish a robust positive expectancy; do NOT emit SHORT entries.
"""
FRAMES_MS={'15m':900000,'30m':1800000,'1h':3600000,'4h':14400000}
THRESHOLDS=(.05,.10,.15,.20,.25,.30,.40,.50)
HORIZONS=(4,24,72)


def crash_watch_events(bars, timeframe):
    step=FRAMES_MS[timeframe]
    if len(bars)<max(65,int(72*3600000/step)+2):
        return []
    # The caller validates that every retained candle is completed,
    # sorted, contiguous and native BingX (never a fallback source).
    current=bars[-1];prior=bars[-2]
    crosses=[];declines={}
    for hours in HORIZONS:
        back=hours*3600000//step
        if len(bars)<=back+1: continue
        old=bars[-1-back]['c'];prev_old=bars[-2-back]['c']
        if min(old,prev_old)<=0:continue
        drop=1-current['c']/old
        previous=1-prior['c']/prev_old
        declines[str(hours)+'h']=round(drop*100,3)
        passed=[int(th*100) for th in THRESHOLDS if drop>=th and previous<th]
        if passed:crosses.append((hours,max(passed)))
    if not crosses:return []
    peak=max(level for _,level in crosses)
    volprev=sum(bar['v'] for bar in bars[-21:-1])/20
    ratio=current['v']/volprev if volprev>0 else None
    detail={'watch':'CRASH_MULTITHRESHOLD_WATCH','threshold_crossed_pct':peak,
            'windows':[{'hours':h,'threshold_pct':level} for h,level in crosses],
            'declines_pct':declines,'close':current['c'],
            'volume_ratio':round(ratio,2) if ratio is not None else None,
            'signal':'WATCH_ONLY_NOT_SHORT','bar_open_ms':current['t'],
            'bar_close_ms':current['t']+step}
    return [detail]


# Presentation and alert cooldown are intentionally separate from detection.
# Every timeframe still records all WATCH events in latest.json.
ALERT_COOLDOWN_MS = 6 * 60 * 60 * 1000
FRAME_LABELS = {'15m':'15м','30m':'30м','1h':'1ч','4h':'4ч'}


def prepare_crash_notifications(events_by_symbol, state, now_ms):
    """One readable Telegram message per coin, not one per timeframe.

    Existing legacy per-timeframe WATCH keys are honored for six hours
    after deployment, avoiding a second batch of identical alerts.
    Escalation to a higher threshold can notify within the cooldown
    for events recorded by this version.
    """
    results = []
    latest_alerts = state.get('crash_alerts', {})
    for symbol, observations in sorted(events_by_symbol.items()):
        if not observations:
            continue
        permitted = []
        for frame, e in observations:
            is_low = e['threshold_crossed_pct'] == 5
            significant = (any(w['hours'] in (4, 24) for w in e['windows'])
                           or e['volume_ratio'] is not None
                           and e['volume_ratio'] >= 1.5)
            if not is_low or significant:
                permitted.append((frame, e))
        if not permitted:
            continue
        level = max(e['threshold_crossed_pct'] for _, e in permitted)
        prior = latest_alerts.get(symbol)
        if prior:
            age = now_ms - prior.get('at_ms', 0)
            if 0 <= age < ALERT_COOLDOWN_MS and level <= prior.get('level', 0):
                continue
        else:
            # Earlier code sent the same event for every 15m/30m/1h/4h.
            # Suppress immediate replay of that already sent old batch.
            legacy = [v for k,v in state.get('notified', {}).items()
                      if k.startswith(symbol + ':') and ':CRASH_WATCH:' in k
                      and isinstance(v,(int,float)) and 0 <= now_ms-v < ALERT_COOLDOWN_MS]
            if legacy:
                continue
        levels = {}
        for _,e in permitted:
            for win in e['windows']:
                h = win['hours']
                levels[h] = max(levels.get(h, 0),win['threshold_pct'])
        frames = sorted({frame for frame,_ in permitted},
                        key=lambda f:('15m','30m','1h','4h').index(f))
        latest = max(permitted, key=lambda item:item[1]['bar_close_ms'])[1]
        ratios = [e['volume_ratio'] for _,e in permitted if e['volume_ratio'] is not None]
        window_summary = ', '.join(f"{h}ч: −{pct}%" for h,pct in sorted(levels.items()))
        volume = f"до {max(ratios):.2f}× среднего" if ratios else "нет данных"
        message = "\n".join([
            f"⚠️ BingX · {symbol}USDT",
            f"Пороги падения: {window_summary}",
            f"Цена: {latest['close']} USDT",
            f"Таймфреймы: {', '.join(FRAME_LABELS[f] for f in frames)}",
            f"Объём (20 свечей): {volume}",
            "Только WATCH — не сигнал для SHORT."
        ])
        key = f"AGG_CRASH:{symbol}:{level}:{latest['bar_close_ms']}"
        results.append((key, message))
    return results
