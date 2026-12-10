"""Local registration decisions, including candidates without a PAPER row."""
import json
from collections import Counter
from datetime import datetime, timezone


def save_cycle(root, rows, observed_ms):
    folder = root / 'windows' / 'local' / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    day = datetime.fromtimestamp(observed_ms / 1000, timezone.utc).strftime('%Y%m%d')
    path = folder / f'registration-{day}.jsonl'
    cycle = {'observed_ms': observed_ms, 'decisions': rows}
    with path.open('a', encoding='utf-8') as output:
        output.write(json.dumps(cycle, ensure_ascii=False) + '\n')
    return {'file': str(path.relative_to(root)),
            'counts': dict(Counter(row['reason'] for row in rows)),
            'decisions': rows}
