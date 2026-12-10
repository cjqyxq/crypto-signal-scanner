"""Independent prospective PAPER experiments. No orders or notifications."""
import json
import math
import statistics
from collections import Counter
from pathlib import Path
from extra_probes import latest as extra_latest, ema
from research_probes import _candidate
from paper_journal import HOLDS, register, advance, summary, with_2r_policy
from market_regime_gate import evaluate_candidate
from short_entry_study import Study, BASES
from hourly_entry_guard import prepare as guard_hourly_entry

VERSION = 'ISOLATED_STRATEGY_LAB_V1_20261128'
NAMES = ('ROLLING_LAB_VWAP_BASE_SHORT_15M', 'ROLLING_LAB_VWAP_TREND_SHORT_15M',
         'ROLLING_LAB_VWAP_RETEST_SHORT_15M',
         'BREAK_LAB_RETEST_LONG_1H', 'BREAK_LAB_RETEST_SHORT_1H',
         'SWEEP_LAB_CONFIRMED_LONG_1H', 'SWEEP_LAB_CONFIRMED_SHORT_1H')
HOLDS.update({n: 48 if n.endswith('15M') else 12 for n in NAMES})
ADDED = tuple(f'{family}_{side}_1H' for family in ('BREAK_LAB_NR7_UTC','MTF_LAB_WEEKLY_FLIP')
              for side in ('LONG','SHORT'))
NAMES += ADDED
HOLDS.update({name: 24 if name.startswith('BREAK_') else 72 for name in ADDED})
FAILED_NR7 = ('SWEEP_LAB_NR7_FAILURE_LONG_1H', 'SWEEP_LAB_NR7_FAILURE_SHORT_1H')
NAMES += FAILED_NR7
HOLDS.update(dict.fromkeys(FAILED_NR7, 24))
VWAP_COST_MODELS = {
    'ROLLING_LAB_VWAP_4H_BASE_15M': .0005,
    'ROLLING_LAB_VWAP_4H_STRESS_15M': .0015,
}
VWAP_COINS = frozenset('BTC ETH SOL XRP DOGE ADA AVAX LINK DOT LTC'.split())
NAMES += tuple(VWAP_COST_MODELS)
HOLDS.update(dict.fromkeys(VWAP_COST_MODELS, 48))
QUALITY_MODELS = ('ROLLING_LAB_VWAP_QUALITY_SHORT_15M',
                  'SWEEP_LAB_BASE_SHORT_1H', 'SWEEP_LAB_TREND_SHORT_1H',
                  'SWEEP_LAB_QUALITY_SHORT_1H')
NAMES += QUALITY_MODELS
HOLDS.update({name:48 if name.endswith('15M') else 12 for name in QUALITY_MODELS})
HOLDS['ROLLING_LAB_VWAP_COMPACT_SHORT_15M']=48
COMPACT_VWAP='ROLLING_LAB_VWAP_BALANCED_SHORT_15M'
NAMES += (COMPACT_VWAP,)
HOLDS[COMPACT_VWAP]=48

def register_cost_pair(journal, candidate, native_market):
    symbol = candidate['symbol']
    if candidate['strategy'] != NAMES[0] or symbol not in VWAP_COINS:
        return 0
    gate = evaluate_candidate(candidate, native_market)
    if not gate['primary_eligible']:
        return 0
    existing = [r for r in journal['trades'] if r['symbol'] == symbol and r['strategy'] in VWAP_COST_MODELS]
    if any(r['status'] in ('open','pending') or r['signal_open_ms'] == candidate['signal_open_ms'] for r in existing):
        return 0
    pair = {'trades': []}
    for model, slip in VWAP_COST_MODELS.items():
        proposal = dict(candidate, strategy=model, paper_slippage_each_side=slip,
                        take=candidate['signal_take_before_2r'], market_regime_gate=gate)
        if not register(pair, with_2r_policy(proposal)):
            return 0
    journal['trades'].extend(pair['trades'])
    return len(pair['trades'])

def pair_stats(rows):
    paired = {}
    for row in rows:
        if row['strategy'] in VWAP_COST_MODELS:
            key = (row['symbol'],row['signal_open_ms'])
            paired.setdefault(key,{})[row['strategy']] = row
    base, stress = VWAP_COST_MODELS
    closed = [pair for pair in paired.values() if all(pair.get(model,{}).get('status')=='closed' for model in VWAP_COST_MODELS)]
    return dict(signals=len(paired), both_closed=len(closed),
                base_net_r=round(sum(pair[base]['net_r'] for pair in closed),6),
                stress_net_r=round(sum(pair[stress]['net_r'] for pair in closed),6),
                status_pairs=dict(Counter(
                    '/'.join(pair.get(m,{}).get('status','missing') for m in VWAP_COST_MODELS)
                    for pair in paired.values())), funding_included=False,
                slippage_each_side=VWAP_COST_MODELS)
STEPS = {'15m': 900000, '1h': 3600000}

def literature_signals(hours):
    """Input is contiguous closed UTC hourly data, already validated by the scanner."""
    if len(hours) < 193:
        return []
    hour = (hours[-1]['t'] // STEPS['1h']) % 24
    close = hours[-1]['c']
    if hour == 23:
        # Daily observation of seven-day return, only when its sign flips.
        previous = hours[-25]['c'] - hours[-193]['c']
        current = close - hours[-169]['c']
        if previous <= 0 < current:
            return [(ADDED[2], 'LONG')]
        if previous >= 0 > current:
            return [(ADDED[3], 'SHORT')]
    if not 1 <= hour <= 6:
        return []
    start = len(hours) - hour - 1
    week = hours[start-168:start]
    ranges = []
    for index in range(0,168,24):
        day = week[index:index+24]
        ranges.append(max(b['h'] for b in day)-min(b['l'] for b in day))
    if ranges[-1] >= min(ranges[:-1]):
        return []
    opening = hours[start]
    # Act only on the first close outside the opening hour in either direction.
    earlier = [b['c'] for b in hours[start+1:-1]]
    if (earlier and opening['l'] <= close <= opening['h']
            and all(opening['l'] <= value <= opening['h'] for value in earlier[:-1])):
        if earlier[-1] < opening['l']:
            return [(FAILED_NR7[0], 'LONG')]
        if earlier[-1] > opening['h']:
            return [(FAILED_NR7[1], 'SHORT')]
    if hour > 5 or any(not opening['l'] <= value <= opening['h'] for value in earlier):
        return []
    if close > opening['h']:
        return [(ADDED[0], 'LONG')]
    if close < opening['l']:
        return [(ADDED[1], 'SHORT')]
    return []

def valid(rows, step, now, cutoff=None):
    if not rows or len(rows) < 125:
        return False
    end = now if cutoff is None else min(now, cutoff)
    if not 0 <= end - (rows[-1]['t'] + step) < step:
        return False
    for i, b in enumerate(rows):
        if b['t'] % step or b['t'] + step > end:
            return False
        if i and b['t'] - rows[i-1]['t'] != step:
            return False
        if not all(math.isfinite(b[k]) for k in ('o','h','l','c','v')):
            return False
        if min(b['o'], b['l'], b['c']) <= 0 or b['v'] < 0:
            return False
        if b['h'] < max(b['o'], b['c'], b['l']) or b['l'] > min(b['o'], b['c']):
            return False
    return True

def candidates(symbol, market, now, observe=None):
    out = []
    def add(name, side, frame, rows, condition, level=None):
        if condition:
            c = _candidate(name, symbol, frame, rows, side)
            if c:c=guard_hourly_entry(c,rows)
            if c:
                c['registered_at_ms'] = now
                if name==COMPACT_VWAP:c['paper_reward_to_stop_ratio']=1.
                if level is not None:c['comparison_retest_level']=level
                out.append(with_2r_policy(c))
    q = market.get((symbol, '15m'), [])
    h = market.get((symbol, '1h'), [])
    if valid(q, STEPS['15m'], now):
        setups, _ = extra_latest(symbol, {(symbol,'15m'): q}, _candidate)
        baseline = any(c['strategy'] == 'ROLLING_VWAP_REV_SHORT_15M' for c in setups)
        prior_band=q[-97:-1]
        band_volume=sum(b['v'] for b in prior_band)
        frozen_level=(sum((b['h']+b['l']+b['c'])/3*b['v'] for b in prior_band)/band_volume
                      +2*statistics.pstdev(b['c'] for b in prior_band)) if band_volume else None
        add(NAMES[0], 'SHORT', '15m', q, baseline, frozen_level)
        add(COMPACT_VWAP,'SHORT','15m',q,baseline,frozen_level)
        cutoff = q[-1]['t'] + STEPS['15m']
        aligned = [b for b in h if b['t'] + STEPS['1h'] <= cutoff]
        trend = valid(aligned, STEPS['1h'], now, cutoff) and (
            ema([b['c'] for b in aligned],20) < ema([b['c'] for b in aligned],50)
            and aligned[-1]['c'] < ema([b['c'] for b in aligned],20))
        add(NAMES[1], 'SHORT', '15m', q, baseline and trend)
        bar=q[-1]
        range_size=bar['h']-bar['l']
        average_volume=statistics.mean(b['v'] for b in q[-21:-1])
        quality=(range_size>0 and average_volume>0 and bar['v']>=1.5*average_volume
                 and (bar['c']-bar['l'])/range_size<=.35)
        add(QUALITY_MODELS[0], 'SHORT', '15m', q, baseline and quality)
        if observe:
            shape=frozen_level is not None and q[-2]['c']>frozen_level and bar['c']<frozen_level and bar['c']<bar['o']
            volume_pass=average_volume>0 and bar['v']>=1.1*average_volume
            observe('VWAP_SHORT',symbol,bar['t'],dict(checked=True,setup=shape,
                volume=shape and volume_pass,risk_candidate=baseline,trend=baseline and trend,
                quality=baseline and quality))
        previous, _ = extra_latest(symbol, {(symbol,'15m'): q[:-1]}, _candidate)
        had_signal = any(c['strategy'] == 'ROLLING_VWAP_REV_SHORT_15M' for c in previous)
        prior = q[-98:-2]
        volume = sum(b['v'] for b in prior)
        if volume:
            level = sum((b['h']+b['l']+b['c'])/3*b['v'] for b in prior)/volume
            level += 2*statistics.pstdev(b['c'] for b in prior)
            b = q[-1]
            add(NAMES[2], 'SHORT', '15m', q,
                had_signal and b['h'] >= level and b['c'] < level and b['c'] < b['o'])
    if valid(h, STEPS['1h'], now):
        for name, side in literature_signals(h):
            add(name, side, '1h', h, True)
        b, p = h[-1], h[-2]
        prior = h[-22:-2]
        high, low = max(r['h'] for r in prior), min(r['l'] for r in prior)
        vol = statistics.mean(r['v'] for r in prior)
        volume_ok = vol > 0 and p['v'] / vol >= 1.2
        sweep_prior=h[-21:-1]
        sweep_level=max(row['h'] for row in sweep_prior)
        sweep_volume=statistics.mean(row['v'] for row in sweep_prior)
        sweep=(sweep_volume>0 and b['v']>=1.2*sweep_volume
               and b['h']>sweep_level and b['c']<sweep_level and b['c']<b['o'])
        downtrend=(ema([row['c'] for row in h],20)<ema([row['c'] for row in h],50)
                   and b['c']<ema([row['c'] for row in h],20)
                   and ema([row['c'] for row in h],20)<ema([row['c'] for row in h[:-3]],20))
        btc_hour=[row for row in market.get(('BTC','1h'),[]) if row['t']<=b['t']]
        btc_bear=(valid(btc_hour,STEPS['1h'],now,b['t']+STEPS['1h'])
                  and ema([row['c'] for row in btc_hour],20)<ema([row['c'] for row in btc_hour],50)
                  and btc_hour[-1]['c']<ema([row['c'] for row in btc_hour],20)
                  and ema([row['c'] for row in btc_hour],20)<ema([row['c'] for row in btc_hour[:-3]],20))
        candle_range=b['h']-b['l']
        confirmed=(candle_range>0 and sweep_volume>0 and b['v']>=1.5*sweep_volume
                   and (b['c']-b['l'])/candle_range<=.35
                   and (b['h']-max(b['o'],b['c']))/candle_range>=.4)
        add(QUALITY_MODELS[1],'SHORT','1h',h,sweep,sweep_level)
        add(QUALITY_MODELS[2],'SHORT','1h',h,sweep and downtrend and btc_bear)
        add(QUALITY_MODELS[3],'SHORT','1h',h,sweep and confirmed)
        if observe:
            shape=b['h']>sweep_level and b['c']<sweep_level and b['c']<b['o']
            observe('SWEEP_SHORT',symbol,b['t'],dict(checked=True,setup=shape,volume=sweep,
                risk_candidate=any(c['strategy']==QUALITY_MODELS[1] for c in out),
                trend=sweep and downtrend and btc_bear,quality=sweep and confirmed))
        add(NAMES[3], 'LONG', '1h', h, volume_ok and p['o'] <= high < p['c']
            and b['l'] <= high and b['c'] > high and b['c'] > b['o'])
        add(NAMES[4], 'SHORT', '1h', h, volume_ok and p['o'] >= low > p['c']
            and b['h'] >= low and b['c'] < low and b['c'] < b['o'])
        add(NAMES[5], 'LONG', '1h', h, volume_ok and p['l'] < low < p['c']
            and p['c'] > p['o'] and b['c'] > p['h'] and b['c'] > b['o'])
        add(NAMES[6], 'SHORT', '1h', h, volume_ok and p['h'] > high > p['c']
            and p['c'] < p['o'] and b['c'] < p['l'] and b['c'] < b['o'])
    return out

def _active_models(root):
    from public_signals import active_models
    return active_models(root)


def update(root, market, now):
    path = Path(root) / 'strategy_lab_log.json'
    journal = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {
        'version': VERSION, 'started_ms': now, 'trades': []}
    # Only validated, fresh closed native data may advance the isolated ledger.
    clean = {key: rows for key, rows in market.items() if key[1] in STEPS
             and valid(rows, STEPS[key[1]], now)}
    advance(journal, clean)
    study=Study(root)
    new_baselines=[]
    accepted = 0
    for symbol in sorted({key[0] for key in clean}):
        for c in candidates(symbol, clean, now,study.observe):
            if c['strategy'] not in _active_models(root):continue  # PUBLIC VERSION allowlist
            accepted += register_cost_pair(journal, c, market)
            if register(journal, c):
                if c['strategy'] in BASES:new_baselines.append(c)
                accepted += 1
                cutoff = c['signal_open_ms'] + STEPS[c['frame']]
                btc = [b for b in clean.get(('BTC','1h'), []) if b['t']+STEPS['1h'] <= cutoff]
                regime = 'UNKNOWN'
                if valid(btc, STEPS['1h'], now, cutoff):
                    fast, slow = (ema([b['c'] for b in btc], n) for n in (20,50))
                    regime = 'UP' if fast > slow*1.002 else 'DOWN' if fast < slow*.998 else 'RANGE'
                journal['trades'][-1]['btc_1h_regime_at_signal'] = regime
    report = dict(version=VERSION, generated_ms=now, started_ms=journal['started_ms'],
                  mode='ISOLATED_PROSPECTIVE_PAPER', new_registered=accepted,
                  strategies=summary(journal), models=list(NAMES),
                  funding_included=False, live_enabled=False,
                  included_in_main_portfolio=False,
                  fee_each_side=0.0005, slippage_each_side=0.0005)
    report['vwap_4h_paired_execution'] = pair_stats(journal['trades'])
    report['compact_vwap'] = dict(model=COMPACT_VWAP,reward_to_stop_ratio=1.,
        status='PROSPECTIVE_PAPER_RETEST',baseline_model=NAMES[0],
        source_signal_rules_unchanged=True,telegram_baseline_replaced=True)
    report['hourly_sweep_entry_policy']=dict(version='SWEEP_1H_STRUCTURE_V1',
        stop='Above signal high with 0.1 ATR buffer; at least original ATR stop',
        max_signal_range_atr=2.5,max_stop_fraction=.06,max_entry_drift_signal_r=.25,
        min_remaining_stop_risk_ratio=.5,applies_to='NEW_1H_SWEEP_SHORT_LAB_ROWS')
    report['hourly_sweep_entry_policy']['trend_variant']='Local and BTC closed 1H bearish EMA alignment and falling EMA20'
    report['short_entry_comparison'] = study.update(new_baselines,journal['trades'],clean,now)
    report['short_quality_comparison'] = dict(
        sweep_models=list(QUALITY_MODELS[1:]),vwap_models=[NAMES[0],NAMES[1],QUALITY_MODELS[0]],
        trend_filter='Closed local 1H EMA20 below EMA50, close below EMA20',
        quality_volume_ratio=1.5,quality_close_fraction_max=.35,
        sweep_upper_wick_fraction_min=.4,validation='PROSPECTIVE_UNVALIDATED',
        baseline_targets_net_r=2,fee_each_side=.0005,slippage_each_side=.0005)
    report['slippage_overrides_by_model'] = VWAP_COST_MODELS
    report['by_btc_1h_regime'] = {regime: summary({'trades': [r for r in journal['trades']
        if r.get('btc_1h_regime_at_signal') == regime]}) for regime in ('UP','DOWN','RANGE','UNKNOWN')}
    for destination, data in ((path, journal), (Path(root)/'strategy_lab_latest.json', report)):
        tmp = destination.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        tmp.replace(destination)
    return report
