"""Offline packaged-worker check; no Docker, key or model request."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path


def check(root):
    root = Path(root).resolve()
    lock = root / 'station' / '.arcade-app.lock'
    if lock.exists():
        raise RuntimeError('Expected a fresh CI package, not an installed station')
    before = {p.relative_to(root / 'station').as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in (root / 'station').rglob('*') if p.is_file()}
    result = subprocess.run([str(root / 'ARCADE-worker')], cwd=root,
                            input='{"action":"info","args":{}}\n',
                            text=True, capture_output=True, timeout=30, check=True)
    rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    assert len(rows) == 1 and rows[0].get('ok') is True, 'Worker did not return one successful reply'
    data = rows[0]['data']
    assert data['system'] == 'Darwin', 'Worker is not native macOS'
    ids = {case['id'] for case in data['cases']}
    assert {'ikea-us-returns-v1', 'tau-retail-cancellation-v1'} <= ids
    lock.unlink(missing_ok=True)
    after = {p.relative_to(root / 'station').as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in (root / 'station').rglob('*') if p.is_file()}
    assert before == after, 'Offline smoke changed station contents'
    print('Packaged Mac worker responds; IKEA and tau-bench cases present. No inference tested.')


if __name__ == '__main__':
    check(sys.argv[1])
