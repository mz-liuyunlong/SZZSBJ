"""Require exact, disjoint Playwright coverage, including declared skips."""
from collections import Counter
import json
from pathlib import Path
import sys


def verify(root):
    def load(name):
        data = json.loads((root / f'{name}.json').read_text(encoding='utf-8'))
        if data['status'] != 'passed' or not data['rows']:
            raise ValueError(f'failed or empty suite: {name}')
        return data['rows']

    expected = Counter(row['id'] for row in load('all'))
    seen = Counter()
    for i in range(1, 4):
        rows = load(i)
        seen.update(row['id'] for row in rows)
        counts = Counter(row['status'] for row in rows)
        print(i, dict(counts), 'test seconds', sum(r['ms'] for r in rows) // 1000)
        for row in rows:
            if row['status'] != 'passed':
                print(row['file'], row['line'], row['status'])
        if set(counts) - {'passed', 'skipped'} or not counts['passed']:
            raise ValueError('incomplete shard')
    if seen != expected or any(v != 1 for v in seen.values()):
        raise ValueError(f'missing {expected - seen}, extra {seen - expected}')
    print('Verified tests:', len(seen))


if __name__ == '__main__':
    verify(Path(sys.argv[1]))
