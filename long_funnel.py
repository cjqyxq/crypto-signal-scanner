"""Read-only diagnosis of PAPER LONG decisions, with persistent first observations."""
from collections import Counter

from directional_portfolio import BASE_LONGS, KEY


def signal_id(candidate):
    return '{symbol}:{frame}:{strategy}:{signal_open_ms}'.format_map(candidate)


class LongFunnel:
    def __init__(self, state, observed_ms):
        self.doc = state.setdefault('long_funnel_v1', {'started_ms': observed_ms, 'signals': {}})
        self.current_ids = set()

    def observe(self, candidate, promoted, regime):
        if candidate.get('strategy') not in BASE_LONGS:
            return
        key = signal_id(candidate)
        self.current_ids.add(key)
        signal = self.doc['signals'].setdefault(key, {'strategy': candidate['strategy']})
        if not signal.get('promoted_id'):
            signal['regime_reason'] = regime.get('reason') or regime.get('status')
            if promoted:
                signal['promoted_id'] = signal_id(promoted)

    def report(self, state, paper, registration_rows, newly_screened):
        registered = {row['id']: row for row in registration_rows}
        raw = {row['id']: row for row in paper.get('trades', [])}
        decisions = {row['id']: row for row in state.get(KEY, {}).get('events', [])}
        report = {}
        for name in BASE_LONGS:
            report[name] = {'found': 0, 'btc_passed': 0, 'registered': 0, 'selected': 0,
                            'opened': 0, 'closed': 0, 'net_r': 0., 'stages': Counter()}
        for key, signal in self.doc['signals'].items():
            counts = report[signal['strategy']]
            counts['found'] += 1
            ident = signal.get('promoted_id')
            if not ident:
                counts['stages']['BTC_OR_SIGNAL: ' + str(signal['regime_reason'])] += 1
                continue
            counts['btc_passed'] += 1
            if key in self.current_ids and not signal.get('cycle_recorded'):
                result = registered.get(ident, {})
                signal['registration'] = result.get('reason', 'NOT_IN_REGISTRATION_LIST')
                signal['first_screen_in_cycle'] = ident in newly_screened
                signal['cycle_recorded'] = True
            if signal.get('registration') != 'REGISTERED':
                counts['stages']['REGISTRATION: ' + signal.get('registration', 'NOT_OBSERVED')] += 1
                continue
            counts['registered'] += 1
            decision = decisions.get(ident)
            if not decision:
                stage = 'NO_PORTFOLIO_DECISION' if signal.get('first_screen_in_cycle') else 'NO_NEW_SCREEN'
            elif decision['decision'] != 'SELECTED':
                stage = decision['decision']
                if stage == 'COUNCIL_NOT_PASS':
                    reasons = decision.get('council_veto', []) + decision.get('council_unverified', [])
                    if reasons:
                        stage += ': ' + ', '.join(reasons)
            else:
                counts['selected'] += 1
                trade = raw.get(ident, {})
                if trade.get('entry_ms') is not None:
                    counts['opened'] += 1
                if trade.get('status') == 'closed':
                    counts['closed'] += 1
                    counts['net_r'] += trade['net_r']
                stage = trade.get('status', 'MISSING_JOURNAL')
                if stage in ('invalid', 'unverifiable'):
                    stage += ': ' + str(trade.get('reason'))
            counts['stages'][stage] += 1
        for counts in report.values():
            counts['net_r'] = round(counts['net_r'], 6)
        return {'started_ms': self.doc['started_ms'], 'found_this_scan': len(self.current_ids),
                'models': report, 'paper_only': True}
