"""Batch low-priority BingX crash WATCH into one hourly Telegram digest.

Strictly notifications, not trades. Every raw watch remains in latest.json.
Market quality is verified from BingX's 24h ticker quoteVolume and bid/ask.
No 24h ticker data -> no newly accepted low-priority WATCH messages.
Keep unsent events in state until sent successfully or expired; don't lose
signals due to the hourly digest window or Telegram transient failures.
"""
from math import isfinite
from crash_watch import prepare_crash_notifications

TICKER_URL='https://open-api.bingx.com/openApi/swap/v2/quote/ticker'
MIN_QUOTE_VOLUME_USDT=500_000.0
MAX_SPREAD_BPS=60.0
DIGEST_INTERVAL_MS=60*60*1000
PENDING_MAX_AGE_MS=2*60*60*1000
MAX_LINES=10


def parse_tickers(payload,now_ms):
    if not isinstance(payload,dict) or str(payload.get('code',0)) not in ('0','00000'):
        raise ValueError('unverified BingX ticker response')
    data=payload.get('data')
    if isinstance(data,dict):
        data=[data]
    if not isinstance(data,list) or not data:
        raise ValueError('empty ticker list')
    out={}
    for row in data:
        if not isinstance(row,dict):continue
        pair=row.get('symbol','')
        if not isinstance(pair,str) or not pair.endswith('-USDT'):continue
        sym=pair[:-5]
        if not sym:continue
        try:
            q=float(row['quoteVolume']);bid=float(row['bidPrice'])
            ask=float(row['askPrice'])
            if not all(isfinite(v) for v in (q,bid,ask)) or q<0 or bid<=0 or ask<=bid:
                continue
            spread=10000*(ask-bid)/((ask+bid)/2)
            if spread<0 or spread>5000:continue
            ts=row.get('closeTime')
            if ts is not None:
                ts=int(ts)
                if ts<100_000_000_000:ts*=1000
                if ts>now_ms+60_000 or now_ms-ts>10*60*1000:
                    continue
            # The documented priceChangePercent is already in percent units
            # (e.g. "-12.5" means -12.5%, NOT -1250%). Missing or invalid
            # percentages leave the existing liquidity/digest flow unchanged.
            change_pct=None
            try:
                raw_change=row.get('priceChangePercent')
                if raw_change is not None:
                    parsed=float(raw_change)
                    if isfinite(parsed) and -100 <= parsed <= 100_000:
                        change_pct=parsed
            except (ValueError,TypeError,OverflowError):
                pass
            out[sym]={'quote_volume_24h_usdt':q,
                      'spread_bps':round(spread,2),'observed_ms':now_ms,
                      'price_change_24h_pct':change_pct}
        except (ValueError,TypeError,KeyError,OverflowError):
            continue
    if not out:raise ValueError('no valid BingX USDT tickers')
    return out


def _summary(symbol,observations,level,quality):
    windows={}
    for _,ev in observations:
        for w in ev.get('windows',[]):
            h=int(w['hours'])
            windows[h]=max(windows.get(h,0),int(w['threshold_pct']))
    span='/'.join(str(h)+'ч' for h in sorted(windows)) or '?'
    q=quality['quote_volume_24h_usdt']
    notional=(f'${q/1_000_000:.1f}M' if q>=1_000_000 else
              f'${q/1_000:.0f}K')
    return (f'{symbol} −{level}% ({span}) · оборот {notional}/24ч'
            f' · спред {quality["spread_bps"]:.0f} б.п.')


def prepare(events_by_symbol,state,now_ms,tickers,
            min_volume=MIN_QUOTE_VOLUME_USDT,max_spread=MAX_SPREAD_BPS):
    """Return (notification or None, diagnostics). Mutates only PENDING state.

    Call delivered(state, now_ms) ONLY when Telegram confirmed the digest.
    Never advance per-symbol alert cooldown before successful delivery.
    """
    pending=state.setdefault('crash_digest_pending',{})
    for symbol,record in list(pending.items()):
        if (not isinstance(record,dict) or
            now_ms-int(record.get('observed_ms',0))>PENDING_MAX_AGE_MS):
            pending.pop(symbol,None)
    alerts=prepare_crash_notifications(events_by_symbol,state,now_ms)
    gate={'raw_symbol_alerts':len(alerts),'low_turnover':0,
          'wide_spread':0,'no_ticker':0,'eligible_new':0}
    for key,_ in alerts:
        _,symbol,level_string,_=key.split(':',3)
        quality=tickers.get(symbol) if isinstance(tickers,dict) else None
        if not quality:
            gate['no_ticker']+=1;continue
        if quality['quote_volume_24h_usdt']<min_volume:
            gate['low_turnover']+=1;continue
        if quality['spread_bps']>max_spread:
            gate['wide_spread']+=1;continue
        level=int(level_string)
        prior=pending.get(symbol)
        # Keep the strongest threshold, never overwrite a stronger unsent
        # alert with weaker/duplicate information.
        if prior and int(prior['level'])>=level:
            continue
        pending[symbol]={'key':key,'level':level,
                         'observed_ms':now_ms,
                         'line':_summary(symbol,events_by_symbol[symbol],level,quality)}
        gate['eligible_new']+=1
    last=int(state.get('crash_digest_last_sent_ms',0))
    due=(not last or now_ms-last>=DIGEST_INTERVAL_MS)
    status={'status':'NO_WATCH_EVENTS','pending':len(pending),
            'interval_minutes':60,'min_quote_volume_24h_usdt':min_volume,
            'max_spread_bps':max_spread,
            'source':'BingX /swap/v2/quote/ticker',
            'gate':gate,'digest_due':due,'telegram_watch_messages_planned':0,
            'raw_watch_events_preserved':True,
            'note':'WATCH only; ticker quoteVolume and spread are snapshots, not future liquidity'}
    if not pending:
        return None,status
    if not due:
        status['status']='PENDING_HOURLY_DIGEST'
        return None,status
    # Do not send stale stored alerts when fresh ticker endpoint is unavailable.
    if not tickers:
        status['status']='TICKER_UNAVAILABLE_RETRY_LATER'
        return None,status
    rows=sorted(pending.items(),key=lambda p:(-p[1]['level'],p[0]))
    shown=rows[:MAX_LINES]
    lines=[f'⚠️ BingX WATCH — обвалы: {len(rows)} монет',
           'Ликвидность: ≥500K USDT/24ч, спред ≤60 б.п.']
    lines += ['• '+row['line'] for _,row in shown]
    if len(rows)>len(shown):
        lines.append(f'Ещё {len(rows)-len(shown)} монет — в журнале сканера.')
    lines.append('Только WATCH. НЕ сигнал на SHORT или LONG.')
    status['status']='DIGEST_READY'
    status['telegram_watch_messages_planned']=1
    status['digest_included']=len(rows)
    return (f'WATCH_DIGEST:{now_ms}', '\n'.join(lines)),status


def delivered(state,now_ms):
    """Acknowledge ALL currently included alerts after successful Telegram send."""
    pending=state.get('crash_digest_pending',{})
    sent=0
    alerts=state.setdefault('crash_alerts',{})
    for symbol,row in pending.items():
        previous=alerts.get(symbol,{})
        alerts[symbol]={'level':max(int(previous.get('level',0)),
                                    int(row['level'])),
                        'at_ms':now_ms}
        sent+=1
    pending.clear()
    state['crash_digest_last_sent_ms']=now_ms
    return sent
