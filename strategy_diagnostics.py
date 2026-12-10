"""PAPER-only research diagnostics: NOT authorization to trade live.
30 closed trades = minimum review checkpoint, never automatic promotion.
"""
from collections import defaultdict

def evaluate(paper_journal):
    groups=defaultdict(list)
    for x in paper_journal.get('trades',[]):
        groups[x['strategy']].append(x)
    result={}
    for model,rs in sorted(groups.items()):
        closed=sorted((x for x in rs if x.get('status')=='closed' and isinstance(x.get('net_r'),(float,int))),
                      key=lambda x:x.get('exit_ms',0))
        wins=sum(x['net_r']>0 for x in closed)
        n=len(closed);total=sum(x['net_r'] for x in closed)
        expectancy=total/n if n else None
        # Count concentration by instrument, without pretending it's diversified.
        by_coin=defaultdict(int)
        for x in closed:by_coin[x['symbol']]+=1
        # Position exposure concentration: the PAPER journal can open correlated
        # long trades at the same time; unmodeled portfolio capital is explicit.
        opens=[x for x in rs if x.get('status')=='open']
        open_same_side=max((sum(x.get('side')==side for x in opens) for side in ('LONG','SHORT')),default=0)
        result[model]={
          'closed':n,'target_closed':30,'wins':wins,'losses':n-wins,
          'mean_net_r':round(expectancy,4) if expectancy is not None else None,
          'gross_close_r':round(total,4),
          'max_same_direction_open_positions':open_same_side,
          'distinct_closed_symbols':len(by_coin),
          'selection_flag':('INSUFFICIENT_PROSPECTIVE_SAMPLE' if n<30 else
                            'REVIEW_ONLY_NEVER_AUTO_LIVE'),
          'early_loss_warning':bool(n>=10 and total<0),
          'historical_robustness_validated':False,
          'portfolio_stress_validated':False,
          'live_allowed':False}
    return result
