"""Shadow-only point-in-time entry gate for prospective BingX PAPER research.

Never veto existing candidate registration, rewrite the historical PAPER journal,
place trades, or claim that PASS predicts profitability. Every input candle must
have been CLOSED by the candidate's signal close; no book snapshot is used.
"""
from math import isfinite

STEPS = {'15m': 900_000, '30m': 1_800_000, '1h': 3_600_000,
         '4h': 14_400_000}
PHOENIX = ('WATCH_PHOENIX_PROXY_LONG_1H',
           'WATCH_PHOENIX_NO_BTC_PROXY_LONG_1H')
CONTINUATION = ('WATCH_CONTINUATION_PROXY_SHORT_1H',)


def _known(market, symbol, frame, signal_close_ms):
    step = STEPS[frame]
    rows = market.get((symbol, frame), [])
    return [r for r in rows if r['t'] + step <= signal_close_ms]


def _ema(values, n=20):
    if len(values) < n:
        return None
    x = values[0]
    a = 2 / (n+1)
    for v in values[1:]:
        x += a*(v-x)
    return x


def _atr(rows, n=14):
    if len(rows) < n+1:
        return None
    true_ranges = []
    for i in range(1, len(rows)):
        b, prev = rows[i], rows[i-1]
        true_ranges.append(max(b['h']-b['l'],
                               abs(b['h']-prev['c']),
                               abs(b['l']-prev['c'])))
    if len(true_ranges) < n:
        return None
    return sum(true_ranges[-n:])/n


def evaluate(candidate, market):
    """Use only the candidate's already-completed native BingX candles.

    Returns a shadow label. FAIL is research exclusion, never an automatic
    prohibition on real/manual trading. UNVERIFIED must not count as a FAIL.
    """
    name = candidate.get('strategy')
    symbol = candidate.get('symbol')
    frame = candidate.get('frame')
    side = candidate.get('side')
    t = candidate.get('signal_open_ms')
    if (candidate.get('source') != 'BingX' or
        frame not in STEPS or side not in ('LONG','SHORT') or
        not isinstance(t, int) or not isinstance(symbol, str)):
        return {'status': 'UNVERIFIED_SHADOW',
                'reasons': ['BAD_CANDIDATE_METADATA'],
                'rule_version': 'V2_FROZEN_PIT'}
    close_ms = t + STEPS[frame]
    bars = _known(market, symbol, frame, close_ms)
    if (len(bars) < 35 or bars[-1]['t'] != t or
        any(bars[i]['t']-bars[i-1]['t'] != STEPS[frame]
            for i in range(max(1,len(bars)-35),len(bars)))):
        return {'status': 'UNVERIFIED_SHADOW',
                'reasons': ['MISSING_CONTIGUOUS_NATIVE_SIGNAL_CANDLES'],
                'rule_version': 'V2_FROZEN_PIT'}

    btc4 = _known(market, 'BTC', '4h', close_ms)
    alt4 = _known(market, symbol, '4h', close_ms)
    if (len(btc4) < 35 or len(alt4) < 35 or
        close_ms-(btc4[-1]['t']+STEPS['4h']) > STEPS['4h'] or
        close_ms-(alt4[-1]['t']+STEPS['4h']) > STEPS['4h']):
        return {'status': 'UNVERIFIED_SHADOW',
                'reasons': ['MISSING_RECENT_CLOSED_4H_CONTEXT'],
                'rule_version': 'V2_FROZEN_PIT'}

    last = bars[-1]
    close = last['c']
    reference = candidate.get('reference_close')
    stop = candidate.get('stop')
    if (not all(isinstance(z,(int,float)) and isfinite(z) and z>0
                for z in (close,reference,stop)) or
        abs(reference/close-1) > .005):
        return {'status': 'UNVERIFIED_SHADOW',
                'reasons': ['INCONSISTENT_SIGNAL_PRICE_OR_STOP'],
                'rule_version': 'V2_FROZEN_PIT'}

    reasons=[]
    risk_pct = abs(close-stop)/close
    if not .005 <= risk_pct <= .08:
        reasons.append('STOP_DISTANCE_OUTSIDE_0_5_TO_8PCT')
    a = _atr(bars)
    e20 = _ema([b['c'] for b in bars])
    if a is None or a <= 0 or e20 is None:
        return {'status': 'UNVERIFIED_SHADOW',
                'reasons': ['ATR_OR_EMA_NOT_AVAILABLE'],
                'rule_version': 'V2_FROZEN_PIT'}
    v20 = sum(b['v'] for b in bars[-21:-1])/20
    if v20 <= 0:
        return {'status': 'UNVERIFIED_SHADOW',
                'reasons': ['VOLUME_REFERENCE_UNAVAILABLE'],
                'rule_version': 'V2_FROZEN_PIT'}
    volume_ratio = last['v']/v20
    min_volume = 1.5 if name in CONTINUATION else 1.2
    if volume_ratio < min_volume:
        reasons.append('NO_VOLUME_CONFIRMATION')
    if (last['h']-last['l']) > 2.5*a:
        reasons.append('EXHAUSTION_BAR_OVER_2_5_ATR')
    sign = 1 if side == 'LONG' else -1
    if sign*(close-e20) > 1.8*a:
        reasons.append('ENTRY_STRETCHED_OVER_1_8_ATR_FROM_EMA20')

    btc_ema = _ema([z['c'] for z in btc4])
    alt_ema = _ema([z['c'] for z in alt4])
    btc_aligned = sign*(btc4[-1]['c']-btc_ema) > 0
    alt_aligned = sign*(alt4[-1]['c']-alt_ema) > 0
    if not btc_aligned:
        reasons.append('BTC_4H_REGIME_OPPOSES_SIDE')

    if name in PHOENIX:
        # A 1h wick-breakout alone is a falling-knife trap: require sustained
        # reclaim of hourly EMA20 and a non-lower recent hourly low.
        h = _known(market, symbol, '1h', close_ms)
        if len(h)<35 or h[-1]['t']+STEPS['1h'] != close_ms:
            return {'status': 'UNVERIFIED_SHADOW',
                    'reasons': ['PHOENIX_1H_CONFIRMATION_UNAVAILABLE'],
                    'rule_version': 'V2_FROZEN_PIT'}
        eh = _ema([z['c'] for z in h])
        if not (h[-1]['c']>eh and h[-2]['c']>eh and
                h[-1]['l'] >= min(z['l'] for z in h[-4:-1])):
            reasons.append('PHOENIX_NO_SUSTAINED_RECLAIM')
    elif name in CONTINUATION:
        h = _known(market, symbol, '1h', close_ms)
        if len(h)<35 or h[-1]['t']+STEPS['1h'] != close_ms:
            return {'status': 'UNVERIFIED_SHADOW',
                    'reasons': ['CONTINUATION_1H_CONFIRMATION_UNAVAILABLE'],
                    'rule_version': 'V2_FROZEN_PIT'}
        if not alt_aligned:
            reasons.append('ALT_4H_NOT_IN_DOWNTREND')
        if not (h[-1]['c']<min(z['l'] for z in h[-4:-1]) and
                h[-1]['c']<e20):
            reasons.append('NO_CONFIRMED_1H_BREAKDOWN')
    elif name and not name.startswith(('SWEEP_', 'FAILED_', 'ROLLING_', 'WATCH_PHOENIX_', 'AAVE_')):
        # For trend-following strategies, require both markets to be aligned.
        if not alt_aligned:
            reasons.append('ALT_4H_REGIME_OPPOSES_SIDE')

    return {'status': 'REJECT_SHADOW' if reasons else 'PASS_SHADOW',
            'reasons': reasons,
            'rule_version': 'V2_FROZEN_PIT',
            'signal_close_ms': close_ms,
            'volume_ratio': round(volume_ratio,3),
            'risk_pct': round(risk_pct*100,3),
            'btc_4h_aligned': btc_aligned,
            'alt_4h_aligned': alt_aligned,
            'uses_future_bars': False,
            'live_allowed': False}
