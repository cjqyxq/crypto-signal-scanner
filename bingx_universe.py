"""Discover native BingX USDT perpetual instruments and rotate a bounded scan.
A complete exchange universe cannot be fetched at 4 timeframes every 15 minutes
within GitHub-hosted runner capacity. Coverage rotates deterministically and
exposes total universe, scanned subset, and unscanned instruments. Read-only.
"""
from datetime import datetime, timezone
from math import isfinite

CONTRACT_URL='https://open-api.bingx.com/openApi/swap/v2/quote/contracts'
CORE=('BTC','ETH','SOL','TRX','DOT','AVAX','XRP','ADA','DOGE','LINK','NEAR','SUI','AAVE','ARB','OP','SEI','INJ','RUNE','BEAT','HOME','M','RAVE','RIVER','SKR','SKYAI')

# BingX lists non-crypto commodity (NCCO*), FX (NCFX*) and stock (NCSK*) derivatives.
# They are outside this crypto-only strategy universe; some report paused
# or discontinuous OHLCV despite appearing in the contracts endpoint.
NON_CRYPTO_PREFIXES = ('NCCO', 'NCFX', 'NCSK')

def extract_symbols(payload, *, include_non_crypto=False):
    if not isinstance(payload,dict) or str(payload.get('code',0)) not in ('0','00000'):
        raise ValueError('unverified BingX contracts response')
    data=payload.get('data')
    if isinstance(data,dict):
        data=data.get('contracts',data.get('list',[]))
    if not isinstance(data,list):raise ValueError('missing contracts list')
    names=set()
    for x in data:
        if not isinstance(x,dict):continue
        symbol=x.get('symbol')
        if not isinstance(symbol,str) or not symbol.endswith('-USDT'):continue
        base=symbol[:-5]
        if not base or not base.replace('_','').isalnum():continue
        if not include_non_crypto and base.startswith(NON_CRYPTO_PREFIXES):continue
        if str(x.get('marketStatus','')).lower() in ('close','closed','suspend','suspended'):continue
        status=str(x.get('status','')).lower()
        if status in ('offline','delisted','closed','suspended','pause'):continue
        names.add(base)
    return sorted(names)

def active_symbols(*journals):
    """Symbols with outstanding virtual positions must not disappear in rotation."""
    active=set()
    for journal in journals:
        if not isinstance(journal,dict):
            continue
        for row in journal.get('trades',[]):
            if (isinstance(row,dict) and
                row.get('status') in ('pending','pending_entry','open') and
                isinstance(row.get('symbol'),str)):
                active.add(row['symbol'])
    return sorted(active)


def rank_crash_tickers(tickers, eligible, min_drop_pct=5.0,
                       min_turnover_usdt=500_000, max_spread_bps=60.0):
    """All-contract *24h ticker* prefilter, never a confirmed OHLCV signal.

    Only native, timestamp-validated BingX tickers from crash_digest.parse_tickers
    are accepted. Invalid/missing fields fail closed. Return most severe first.
    """
    out = []
    for symbol in eligible:
        row = tickers.get(symbol) if isinstance(tickers, dict) else None
        if not isinstance(row, dict):
            continue
        try:
            change = float(row['price_change_24h_pct'])
            turnover = float(row['quote_volume_24h_usdt'])
            spread = float(row['spread_bps'])
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        if not all(isfinite(x) for x in (change, turnover, spread)):
            continue
        if (-100 <= change <= -min_drop_pct and
                turnover >= min_turnover_usdt and 0 <= spread <= max_spread_bps):
            out.append((change, -turnover, symbol))
    out.sort()
    return [symbol for _, _, symbol in out]


def select(payload, state, core=CORE, rotating=40, pinned=(),
           tickers=None, spotlight_limit=6, min_rotation=5):
    universe=extract_symbols(payload)
    if not universe:raise ValueError('empty native BingX USDT universe')
    all_listed=extract_symbols(payload,include_non_crypto=True)
    all_set=set(universe)
    priority=[x for x in dict.fromkeys(core) if x in all_set]
    pinned_set=set(pinned)
    active=[x for x in sorted(pinned_set) if x in all_set and x not in priority]
    priority+=active
    rest=[x for x in universe if x not in priority]
    rotating=max(0,min(100,int(rotating)))
    # Keep the existing CORE + rotating budget, never dropping active PAPER.
    target=len([x for x in dict.fromkeys(core) if x in all_set])+rotating
    remaining=max(0,target-len(priority))
    tickers = tickers if isinstance(tickers, dict) else {}
    ranked = rank_crash_tickers(tickers, universe)
    spotlight_capacity=min(max(0,remaining-max(0,int(min_rotation))),
                           max(0,int(spotlight_limit)))
    spotlight_symbols=[x for x in ranked if x in rest][:spotlight_capacity]
    spotlight_set=set(spotlight_symbols)
    # Rotate through the *full* remaining universe, including symbols that are
    # currently spotlighted. Advance past examined indices for fairness.
    offset=int(state.get('universe_rotation_cursor',0))%len(rest) if rest else 0
    rotating_symbols=[]
    examined=0
    while (examined<len(rest) and
           len(rotating_symbols)<remaining-len(spotlight_symbols)):
        symbol=rest[(offset+examined)%len(rest)]
        examined+=1
        if symbol not in spotlight_set:
            rotating_symbols.append(symbol)
    selected=priority+spotlight_symbols+rotating_symbols
    state['universe_rotation_cursor']=(offset+examined)%len(rest) if rest else 0
    info={'source':'BingX /swap/v2/quote/contracts',
          'total_listed_usdt':len(all_listed),
          'eligible_crypto_usdt':len(universe),
          'excluded_non_crypto':len(all_listed)-len(universe),
          'selected_for_scan':len(selected),
          'priority_count':len(priority),
          'active_paper_pinned_count':len(active),
          'active_paper_not_listed':sorted(pinned_set-all_set),
          'priority_exceeds_normal_budget':len(priority)>target,
          'rotating_count':len(rotating_symbols),
          'ticker_24h_screened_count':sum(1 for x in universe if
              isinstance(tickers.get(x),dict) and
              tickers[x].get('price_change_24h_pct') is not None),
          'ticker_24h_crash_watch_count':len(ranked),
          'ticker_24h_crash_watch_top':[{
              'symbol':x,
              'drop_24h_pct':round(-float(tickers[x]['price_change_24h_pct']),3),
              'quote_volume_24h_usdt':round(float(tickers[x]['quote_volume_24h_usdt']),2),
              'spread_bps':tickers[x]['spread_bps'],
              'status':'TICKER_WATCH_ONLY_NOT_SHORT'
          } for x in ranked[:20]],
          'ticker_spotlight_symbols':spotlight_symbols,
          'ticker_spotlight_count':len(spotlight_symbols),
          'ticker_spotlight_note':'24h rolling ticker alerts require CLOSED BingX OHLCV confirmation',
          'unscanned_this_cycle':len(universe)-len(selected),
          'rotation_cursor':state['universe_rotation_cursor'],
          'full_universe_scanned_this_cycle':len(universe)==len(selected),
          'status':('ROTATING_WITH_TICKER_PREFILTER_NOT_FULL_OHLCV'
                    if tickers else 'ROTATING_NOT_FULL_SIMULTANEOUS_COVERAGE'),
          'symbols':selected}
    return selected,info
