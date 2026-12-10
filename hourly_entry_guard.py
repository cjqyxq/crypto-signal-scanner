"""Frozen structural stop and observation-drift guard for new 1H Sweep shorts."""
VERSION='SWEEP_1H_STRUCTURE_V1'


def prepare(candidate,bars):
    c=dict(candidate)
    if not (c['frame']=='1h' and c['side']=='SHORT' and c['strategy'].startswith('SWEEP_LAB_')):
        return c
    b=bars[-1]
    atr=(c['stop']-c['reference_close'])/1.5
    context=bars[-2:] if c['strategy']=='SWEEP_LAB_CONFIRMED_SHORT_1H' else bars[-1:]
    if atr<=0 or any(row['h']-row['l']>2.5*atr for row in context):
        return None
    high=max(row['h'] for row in context)
    c['stop']=max(c['stop'],high+.1*atr)
    risk=c['stop']-c['reference_close']
    if not .003<=risk/c['reference_close']<=.06:
        return None
    c['take']=c['reference_close']-1.5*risk
    if c['take']<=0:return None
    c['entry_guard']=dict(version=VERSION,signal_high=high,signal_low=b['l'],
        initial_risk=risk,max_abs_drift_r=.25,min_remaining_risk_ratio=.5,
        min_stop_fraction=.003,max_stop_fraction=.06)
    return c


def rejection(record,entry):
    guard=record.get('entry_guard')
    if not guard:return None
    risk=guard['initial_risk']
    if abs(entry-record['reference_close'])>guard['max_abs_drift_r']*risk:
        return 'entry_moved_over_0_25_signal_risk'
    if abs(entry-record['stop'])<guard['min_remaining_risk_ratio']*risk:
        return 'entry_too_close_to_frozen_stop'
    if not guard['min_stop_fraction']<=abs(entry-record['stop'])/entry<=guard['max_stop_fraction']:
        return 'entry_stop_distance_outside_guard_band'
    return None
