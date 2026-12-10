"""Continue council selection using the original fixed signal target policy."""
import json
from pathlib import Path
from paper_journal import register, advance


def update(root, paper, fresh, market, journal_name='council_legacy_targets.json'):
    path = Path(root) / journal_name
    journal = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'trades': []}
    advance(journal, market)
    raw = {row['id']: row for row in paper['trades']}
    for screen in fresh:
        row = raw.get(screen['id'])
        if not row or row['status'] != 'pending':
            continue
        candidate = dict(row)
        candidate['take'] = row.get('signal_take_before_2r', row['take'])
        candidate['paper_slippage_each_side'] = row.get('slippage_each_side', .0005)
        candidate.pop('paper_target_policy', None)
        register(journal, candidate)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(journal,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    temporary.replace(path)
    overrides = {row['id']: row for row in journal['trades']}
    return {'trades': [overrides.get(row['id'],row) for row in paper['trades']]}
