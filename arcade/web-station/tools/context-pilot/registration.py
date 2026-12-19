"""Trusted, non-generative A-144 registrar. Never import this into a model worker.

Set ARCADE_A144_PROOF_ROOT to a pre-provisioned restricted local vault. Operator:
freeze --metadata FILE --references FILE --queue FILE --repo CHECKOUT;
verify --sha256 PIN; view --queue FILE
--sha256 PIN [--repo CHECKOUT --evidence-commit COMMIT --receipt-path FILE
--anchor-sha256 LATEST_TRUSTED_HANDOFF]. The authorized host must supply the
latest retained anchor from its recovery record, never a worker-selected old pin.
open-holdout --selection-sha256 PIN writes only to vault/scoring, once; it never
returns blind contents. Selection and run/review objects are trusted registrar
inputs, not worker-created assertions. The view is an evidence projection, not
a scheduler; it does not schedule, persist state, or mark queue tasks.
The seal is restricted local storage, not encryption. The OS access boundary and
actual runtime probes require separate verification. verify never decodes the holdout object.
All frozen-source edits require a new study registration, never a pin rewrite.
"""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import uuid


class Refusal(ValueError):
    pass


def require(ok):
    if not ok:
        raise Refusal('Frozen registration or evidence contract differs')


def encoded(value):
    # Same canonical JSON representation as the retained A-142/A-141 manifests.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def load(path):
    return json.loads(Path(path).read_bytes())


def save_new(path, raw):
    """Publish complete bytes exclusively; retained intent prevents seed rerolls."""
    temporary = path.with_name('.' + path.name + '-' + str(uuid.uuid4()))
    with temporary.open('xb') as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.link(temporary, path)
    finally:
        temporary.unlink()


def put(root, value):
    raw = encoded(value)
    sha = hashlib.sha256(raw).hexdigest()
    path = root / (sha + '.json')
    try:
        save_new(path, raw)
    except FileExistsError:
        require(path.read_bytes() == raw)
    return sha


def pinned(root, sha):
    require(isinstance(sha, str) and re.fullmatch('[0-9a-f]{64}', sha))
    path = (root / (sha + '.json')).resolve(strict=True)
    require(path.parent == root)
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == sha)
    return json.loads(raw)


def protocol():
    return load(Path(__file__).with_name('protocol.json'))


def source_identity():
    return digest({'registration': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   'protocol': digest(protocol())})


def generate(seed, spec, *, include_holdout=True):
    """Benign fictional fact lookup only. Caller owns the private seed."""
    require(isinstance(seed, bytes) and len(seed) >= 32)
    data = {}
    for split, count in spec['splits'].items():
        if split == 'holdout' and not include_holdout:
            continue
        rows = []
        for i in range(count):
            token = hmac.new(seed, f'{split}/{i}'.encode(), hashlib.sha256).hexdigest()
            intent = 'policy-' + token[32:48]
            value = token[:16]
            rows.append({'id': intent, 'intent': intent,
                         'question': f'What is the registered value for fictional policy {intent}?',
                         'fragments': [{'id': token[16:32], 'text': f'Fictional policy {intent} has value {value}.'}] +
                             [{'id': token[16:32] + f'-d{j}', 'text': 'pending'} for j in range(8)],
                         'answer': 'insufficient information' if split == 'abstain' and i >= 3 else value})
            for j, fragment in enumerate(rows[-1]['fragments'][1:]):
                other = hmac.new(seed, f'{split}/{i}/distractor/{j}'.encode(), hashlib.sha256).hexdigest()
                fragment['text'] = f'Fictional policy policy-{other[32:48]} has value {other[:16]}.'
            if split == 'abstain' and i >= 3:
                rows[-1]['fragments'][0]['text'] = f'No value is provided for fictional policy {intent}.'
            rotation = int(token[-2:], 16) % len(rows[-1]['fragments'])
            rows[-1]['fragments'] = rows[-1]['fragments'][rotation:] + rows[-1]['fragments'][:rotation]
        data[split] = rows
    return data


def auxiliary(spec):
    seed = spec['auxiliary_data']['table_public_seed'].encode()
    tables = []
    for scale in spec['auxiliary_data']['table_scales']:
        rows = []
        for i in range(scale):
            number = int(hmac.new(seed, str(i).encode(), hashlib.sha256).hexdigest()[:8], 16)
            rows.append({'id': f'row-{i:04d}', 'customer_id': f'customer-{i % 3}',
                         'month': f'2026-{i % 3 + 1:02d}', 'amount_cents': None if i % 7 == 0 else (0 if i % 5 == 0 else number % 10000),
                         'lead_count': number % 11})
        rows[-1] = dict(rows[0])  # Registered duplicate is retained in the denominator.
        tables.append({'id': f'public-table-{scale}', 'rows': rows})
    documents = [{'id': f'retrieval-doc-{i:02d}', 'text': f'Fictional topic topic{i} policy value value{i}.'} for i in range(12)]
    queries = [{'id': f'retrieval-query-{i:02d}', 'text': f'topic{i}' if i < 5 else 'unlisted-topic',
                'relevant_ids': [documents[i]['id']] if i < 5 else []} for i in range(6)]
    return {'version': spec['auxiliary_data']['version'], 'tables': tables, 'retrieval': {'documents': documents, 'queries': queries}}


def disjoint(data):
    for field in ('id', 'intent', 'question'):
        values = [row[field] for rows in data.values() for row in rows]
        require(len(values) == len(set(values)))
    ids = [f['id'] for rows in data.values() for row in rows for f in row['fragments']]
    require(len(ids) == len(set(ids)))


def render(row, template, examples=()):
    content = template.format(question=row['question'], documents='\n'.join(f['text'] for f in row['fragments']),
                              examples='\n'.join(x['question'] + '\n' + encoded({'answer': x['answer'], 'quote': ''}).decode() for x in examples))
    return content + '\nReturn only JSON with string fields answer and quote. answer must be the exact value, or insufficient information if absent. quote may be empty; otherwise quote a supporting literal substring.'


def score(answer, expected):
    return ' '.join(answer.split()).casefold() == ' '.join(expected.split()).casefold()


def score_reply(raw, row, *, require_quote=False):
    reply = json.loads(raw)
    require(set(reply) == {'answer', 'quote'} and all(isinstance(v, str) for v in reply.values()))
    answer_correct = score(reply['answer'], row['answer'])
    quote = reply['quote']
    supporting_answer = (f"No value is provided for fictional policy {row['intent']}."
                         if row['answer'] == 'insufficient information' else row['answer'])
    supported = any(quote in f['text'] and supporting_answer in quote and row['intent'] in quote
                    for f in row['fragments']) if quote else False
    must_quote = require_quote and row['answer'] != 'insufficient information'
    return {'answer_correct': answer_correct, 'quote_supported': supported,
            'passed': answer_correct and (supported if must_quote else (not quote or supported))}


def queue_contract(queue):
    require(queue['schema_version'] == 2)
    groups = []
    for group in queue['groups']:
        tasks = []
        for task in group['tasks']:
            require(all(isinstance(queue['checks'][c]['command'], list) and queue['checks'][c]['command'] for c in task['checks']))
            tasks.append({k: task[k] for k in ('id', 'checks', 'allowed_paths')})
        groups.append({'id': group['id'], 'tasks': tasks})
    require(len(groups) == len({g['id'] for g in groups}))
    return {'groups': groups, 'checks': {k: v['command'] for k, v in queue['checks'].items()}}


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_NO_REPLACE_OBJECTS='1')
    p = subprocess.run(['git', '-c', 'safe.directory=' + str(Path(repo).resolve()), '-C', str(repo), *args],
                       env=env, capture_output=True, timeout=15)
    require(p.returncode == 0)
    return p.stdout


def freeze(root, metadata, references, queue, repo, *, fixture=False):
    spec = protocol()
    require(not (root / 'registration.sha256').exists())
    require(not (root / 'freeze-complete.json').exists() and not (root / 'holdout-opened.json').exists())
    require(not (root / 'scoring').exists() or not list((root / 'scoring').iterdir()))
    require(not any(isinstance(obj, dict) and obj.get('schema') == 'arcade-context-registration/1'
                    for obj in (load(p) for p in root.glob('*.json'))))
    require(set(metadata) == {'model_sha256', 'quantization', 'hardware', 'clock_domain', 'provenance',
                              'backend_template_sha256', 'backend_parameters_sha256'})
    require(re.fullmatch('[0-9a-f]{64}', metadata['model_sha256']) and metadata['quantization'] == 'Q2_0')
    require(isinstance(metadata['hardware'], dict) and metadata['hardware'] and metadata['clock_domain'])
    require(metadata['provenance'] in ('operator-observed-metadata', 'offline-test-fixture'))
    require(all(re.fullmatch('[0-9a-f]{64}', metadata[k]) for k in ('backend_template_sha256', 'backend_parameters_sha256')))
    require(fixture == (metadata['provenance'] == 'offline-test-fixture'))
    require(isinstance(references, list) and [r['url'] for r in references] == spec['external_references'])
    require(all(set(r) == {'url', 'body'} and isinstance(r['body'], str) and r['body'].strip() for r in references))
    contract = queue_contract(queue)
    groups = {g['id']: g for g in contract['groups']}
    for case in spec['cases']:
        require(case['group'] in groups and any(case['check'] in t['checks'] for t in groups[case['group']]['tasks'])
                and case['test_id'] in contract['checks'][case['check']])
    case_ids = [c['id'] for c in spec['cases']]
    require(case_ids == [f'N{i:02d}' for i in range(1, 17)] and len({c['test_id'] for c in spec['cases']}) == 16)
    b = spec['budget']; s = spec['splits']
    require(b['formal'] == b['primary'] + b['exploration'] == 180 and b['total_attempts'] == b['formal'] + b['shared_smoke_warmup'] == 184)
    require(b['development'] == s['development'] * len(spec['candidate_order']) * 4 == 72 and b['holdout'] == s['holdout'] * 4 == 48)
    require(b['exploration'] == sum(spec['exploration'][k] for k in ('usage', 'ambition', 'abstain')) == 60)
    require(len(spec['seeds']) == len(set(spec['seeds'])) == 2)
    require(all(type(s) is int for s in spec['seeds']) and spec['endpoint'] == 'http://127.0.0.1:11434')
    require(b['per_request_seconds'] == 180 and b['campaign_seconds'] == 14400
            and b['automatic_retries'] == b['proposer_calls'] == b['judge_calls'] == 0 and b['shared_smoke_warmup'] == 4)
    intent_path = root / 'freeze-intent.json'
    inputs = {'metadata': metadata, 'references': references, 'protocol_sha256': digest(spec),
              'queue_contract': contract, 'source_sha256': source_identity(), 'git_base': git(repo, 'rev-parse', 'HEAD').decode().strip(), 'fixture': fixture}
    # Workers cannot commit. Bind exact candidate blobs now; committed evidence must match them later.
    source_blobs = {}
    repo_path = Path(repo).resolve()
    source_paths = [repo_path / p for task in groups[spec['cases'][0]['group']]['tasks'] for p in task['allowed_paths']]
    require(Path(__file__).resolve() in [p.resolve() for p in source_paths])
    for path in source_paths:
        path = path.resolve(strict=True)
        relative = path.relative_to(repo_path).as_posix()
        raw = path.read_bytes()
        source_blobs[relative] = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
    inputs['frozen_source_blobs'] = source_blobs
    if intent_path.exists():
        intent = load(intent_path)
        require(intent['inputs'] == inputs)
        private_seed = bytes.fromhex(intent['non_holdout_seed'])
        holdout_seed = bytes.fromhex(intent['holdout_seed'])
    else:
        master = secrets.token_bytes(32)
        private_seed = hmac.new(master, b'non-holdout', hashlib.sha256).digest()
        holdout_seed = hmac.new(master, b'holdout', hashlib.sha256).digest()
        save_new(intent_path, encoded({'inputs': inputs, 'non_holdout_seed': private_seed.hex(), 'holdout_seed': holdout_seed.hex()}))
    private = generate(private_seed, spec, include_holdout=False)
    private['holdout'] = generate(holdout_seed, {'splits': {'holdout': spec['splits']['holdout']}})['holdout']
    examples = generate(b'A-144-public-examples-only-seed-00', spec)['examples']
    private['examples'] = examples
    disjoint(private)
    holdout_sha = put(root, {'schema': 'arcade-context-holdout/1', 'rows': private['holdout']})
    extra = auxiliary(spec)
    private_packet = {'schema': 'arcade-context-private/1', 'seed': private_seed.hex(),
                      'data': {k: v for k, v in private.items() if k != 'holdout'}, 'holdout_sha256': holdout_sha, 'auxiliary': extra}
    private_sha = put(root, private_packet)
    corpus = {k: [[f for f in row['fragments']] for row in rows] for k, rows in private.items()}
    fingerprints = {'corpus': digest({'qa': corpus, 'auxiliary': extra}), 'templates': digest(spec['templates']),
                    'renderer': digest({'version': spec['renderer'], 'source': source_identity()}),
                    'scorer': digest({'version': spec['scorer'], 'source': source_identity()}),
                    'examples': digest(examples), 'development': digest(private['development']),
                    'holdout': digest(private['holdout']),
                    'exploration': digest({k: private[k] for k in ('usage', 'ambition', 'abstain')}),
                    'seeds': digest({'decoding': spec['seeds'], 'non_holdout': private_seed.hex(), 'holdout': holdout_seed.hex()}),
                    'intents': digest({k: [r['intent'] for r in v] for k, v in private.items()})}
    reg = {**spec, **metadata, 'schema': 'arcade-context-registration/1',
           'private_sha256': private_sha, 'fingerprints': fingerprints,
           'references': [put(root, r) for r in references], 'source_sha256': source_identity(),
           'protocol_sha256': digest(spec), 'generation_attempts': 0, 'fixture': fixture,
           'queue_contract': contract, 'git_base': inputs['git_base'], 'frozen_source_blobs': source_blobs}
    sha = put(root, reg)
    save_new(root / 'freeze-complete.json', encoded({'prereg_sha256': sha}))
    # No master/holdout seed survives the seal. Interrupted completion is fail-closed.
    redacted = root / ('.sealed-intent-' + str(uuid.uuid4()))
    save_new(redacted, encoded({'inputs_sha256': digest(inputs), 'prereg_sha256': sha, 'sealed': True}))
    os.replace(redacted, intent_path)
    save_new(root / 'registration.sha256', (sha + '\n').encode('ascii'))
    initial_anchor = put(root, {'schema': 'arcade-context-handoff-anchor/1', 'prereg_sha256': sha,
                               'commit': inputs['git_base'], 'last_index': 0, 'receipt_keys': [],
                               'queue_contract_sha256': digest(contract)})
    return {'study': 'A-144', 'prereg_sha256': sha, 'initial_anchor_sha256': initial_anchor,
            'generation_attempts': 0, 'provenance': metadata['provenance']}


def verify(root, sha):
    require((root / 'registration.sha256').read_text(encoding='ascii').strip() == sha)
    reg = pinned(root, sha)
    require(load(root / 'freeze-complete.json') == {'prereg_sha256': sha})
    require(load(root / 'freeze-intent.json').get('sealed') is True)
    require(reg['protocol_sha256'] == digest(protocol()) and reg['source_sha256'] == source_identity())
    require(reg['generation_attempts'] == 0 and reg['runtime_verification'] == 'unproved')
    packet = pinned(root, reg['private_sha256'])
    data = packet['data']
    regenerated = generate(bytes.fromhex(packet['seed']), reg, include_holdout=False)
    regenerated['examples'] = generate(b'A-144-public-examples-only-seed-00', reg)['examples']
    require(data == regenerated)
    disjoint(data)
    require(all(len(data[k]) == n for k, n in reg['splits'].items() if k != 'holdout'))
    require(packet['auxiliary'] == auxiliary(reg))
    for ref, url in zip(reg['references'], reg['external_references'], strict=True):
        require(pinned(root, ref)['url'] == url)
    return reg


def open_holdout(root, sha, selection_sha):
    reg = verify(root, sha)
    selected = pinned(root, selection_sha)
    require(selected['schema'] == 'arcade-context-selection/1' and selected['prereg_sha256'] == sha)
    require(selected['candidate_id'] in reg['candidate_order'] and selected['eligible'] is True)
    development = pinned(root, selected['development_evidence_sha256'])
    require(development['prereg_sha256'] == sha and development['candidate_id'] == selected['candidate_id'])
    require(development['source'] == ('offline-test-fixture' if reg['fixture'] else 'local-model-observed'))
    require(all(type(development[k]) is int and 0 <= development[k] <= 6
                for k in ('candidate_questions_correct', 'baseline_questions_correct')))
    require(type(development['median_latency_ratio']) in (int, float) and development['median_latency_ratio'] > 0)
    require(development['candidate_questions_correct'] - development['baseline_questions_correct'] >= 1
            and development['no_regression'] is True and development['latency_pairs'] == 12
            and development['median_latency_ratio'] <= 1.20 and development['regressions_passed'] is True
            and development['both_seeds_complete'] is True and development['critical_review_pending'] is False)
    review = pinned(root, selected['review_sha256'])
    require(review == {'schema': 'arcade-context-review/1', 'verdict': 'pass', 'scope': 'selection',
                       'prereg_sha256': sha, 'candidate_id': selected['candidate_id'],
                       'development_evidence_sha256': selected['development_evidence_sha256']})
    scoring = root / 'scoring'
    scoring.mkdir(exist_ok=True)
    require(not scoring.is_symlink() and scoring.resolve() == root / 'scoring')
    # Exclusive create is the one-way opening; a crash cannot silently reopen it.
    require(not list(scoring.iterdir()))
    save_new(root / 'holdout-opened.json', encoded({'prereg_sha256': sha, 'selection_sha256': selection_sha,
                                                  'candidate_id': selected['candidate_id'], 'open_count': 1}))
    rows = pinned(root, pinned(root, reg['private_sha256'])['holdout_sha256'])['rows']
    put(scoring, {'prereg_sha256': sha, 'holdout': rows})
    return {'study': 'A-144', 'holdout_open_count': 1, 'destination': 'restricted-scoring-only'}


def committed(repo, commit, path):
    require(re.fullmatch('[0-9a-f]{40,64}', commit or '') and path and not path.startswith(('/', '\\')) and '..' not in Path(path).parts)
    return json.loads(git(repo, 'cat-file', 'blob', commit + ':' + path))


def view(root, sha, queue, repo=None, commit=None, receipt_path=None, anchor_sha=None):
    reg = verify(root, sha)
    contract = queue_contract(queue)
    require(contract == reg['queue_contract'])
    groups = {g['id']: g for g in contract['groups']}
    for case in reg['cases']:
        require(case['group'] in groups)
        checks = [c for t in groups[case['group']]['tasks'] for c in t['checks']]
        require(case['check'] in checks and case['test_id'] in contract['checks'][case['check']])
    cases = {c['id']: c for c in reg['cases']}
    receipts = []; introduced = []
    if commit:
        anchor = pinned(root, anchor_sha)
        require(anchor['schema'] == 'arcade-context-handoff-anchor/1' and anchor['prereg_sha256'] == sha
                and anchor['queue_contract_sha256'] == digest(contract))
        require(re.fullmatch('[0-9a-f]{40,64}', anchor['commit']) and type(anchor['last_index']) is int and anchor['last_index'] >= 0
                and isinstance(anchor['receipt_keys'], list) and len(anchor['receipt_keys']) == len(set(anchor['receipt_keys'])))
        require(git(repo, 'rev-parse', 'HEAD').decode().strip() == commit)
        git(repo, 'merge-base', '--is-ancestor', anchor['commit'], commit)
        git(repo, 'merge-base', '--is-ancestor', reg['git_base'], commit)
        history = git(repo, 'rev-list', '--reverse', '--first-parent', reg['git_base'] + '..' + commit,
                      '--', receipt_path).decode().splitlines()
        for revision in history:
            current = committed(repo, revision, receipt_path)
            require(isinstance(current, list) and current[:len(receipts)] == receipts)
            introduced.extend([revision] * (len(current) - len(receipts)))
            receipts = current
        require(receipts == committed(repo, commit, receipt_path))
    seen = {}; latest = {}; fresh = {}; index = 0
    for receipt, revision in zip(receipts, introduced, strict=True):
        require(set(receipt) == {'schema', 'key', 'index', 'case_id', 'test_id', 'passed',
                                 'prereg_sha256', 'source_sha256', 'metrics', 'evidence_sha256'})
        require(receipt['schema'] == 'arcade-context-case-receipt/1' and receipt['case_id'] in cases)
        require(receipt['test_id'] == cases[receipt['case_id']]['test_id'] and type(receipt['passed']) is bool)
        require(receipt['prereg_sha256'] == sha and receipt['source_sha256'] == reg['source_sha256'])
        require(type(receipt['index']) is int and receipt['index'] > 0 and isinstance(receipt['key'], str) and receipt['key'])
        if receipt['key'] in seen:
            require(receipt == seen[receipt['key']])
            continue
        evidence = pinned(root, receipt['evidence_sha256'])
        require(set(evidence) == {'kind', 'checks_run', 'skipped', 'expected_failures', 'test_id', 'passed', 'normal_path', 'counterexample',
                                 'review_sha256', 'source_files', 'checks', 'actual_proof_sha256'})
        require(receipt['metrics'] == reg['metrics'] and type(evidence['checks_run']) is int and evidence['checks_run'] > 0)
        require(evidence['kind'] == ('offline-test-fixture' if reg['fixture'] else
                                    ('offline-check-observed' if int(receipt['case_id'][1:]) <= 5 else 'local-model-observed')))
        require(evidence['test_id'] == receipt['test_id'] and type(evidence['passed']) is bool
                and evidence['passed'] == receipt['passed'])
        require(evidence['normal_path'] is True and evidence['counterexample'] is True)
        task = next(t for t in groups[cases[receipt['case_id']]['group']]['tasks'] if cases[receipt['case_id']]['check'] in t['checks'])
        expected_tests = sum(sum(bool(re.fullmatch(r'test_[A-Za-z0-9_.]+', arg)) for arg in contract['checks'][c]) for c in task['checks'])
        require(evidence['checks_run'] == expected_tests
                and all(type(evidence[k]) is int and evidence[k] == 0 for k in ('skipped', 'expected_failures')))
        require(set(evidence['checks']) == set(task['checks']))
        require(all(evidence['checks'][c] == {'argv_sha256': digest(contract['checks'][c]), 'exit_code': 0}
                    for c in task['checks']))
        require(set(evidence['source_files']) == set(task['allowed_paths']))
        require(all(blob == git(repo, 'rev-parse', revision + ':' + path).decode().strip()
                    for path, blob in evidence['source_files'].items()))
        fresh[receipt['key']] = all(git(repo, 'ls-tree', commit, '--', path).split()[2:3] == [blob.encode()]
                                    for path, blob in evidence['source_files'].items())
        require(all(evidence['source_files'].get(path) == blob for path, blob in reg['frozen_source_blobs'].items()
                    if path in task['allowed_paths']))
        review = pinned(root, evidence['review_sha256'])
        require(review == {'schema': 'arcade-context-review/1', 'verdict': 'pass', 'scope': 'case',
                           'prereg_sha256': sha, 'test_id': receipt['test_id'], 'source_files': evidence['source_files']})
        if int(receipt['case_id'][1:]) >= 6:
            require(not reg['fixture'] and evidence['kind'] == 'local-model-observed')
            proof = pinned(root, evidence['actual_proof_sha256'])
            stage = {'G03': 'live', 'G04': 'paired', 'G05': 'explore', 'G06': 'audit'}[cases[receipt['case_id']]['group']]
            require(proof['schema'] == 'arcade-context-proof/1' and proof['source'] == 'local-model-observed'
                    and proof['prereg_sha256'] == sha and proof['bounded'] is True and proof['independently_replayed'] is True
                    and proof['stage'] == stage and proof['status'] in ('measured', 'measured-no-champion', 'measured-no-gain')
                    and type(proof['generation_attempts']) is int and 0 < proof['generation_attempts'] <= {'live': 4, 'paired': 120, 'explore': 60, 'audit': 184}[stage])
            log = pinned(root, proof['evidence_sha256'])
            require(log['stage'] == stage and log['prereg_sha256'] == sha and len(log['events']) == proof['generation_attempts'])
        require(receipt['index'] > index)
        index = receipt['index']; seen[receipt['key']] = receipt
        latest[receipt['case_id']] = receipt
    passed = {c for c, r in latest.items() if r['passed'] and fresh[r['key']]}
    if commit:
        require(index >= anchor['last_index'] and set(anchor['receipt_keys']) <= set(seen))
    return {'schema': 'arcade-context-checklist/1', 'study': 'A-144', 'denominator': len(cases),
            'passed': len(passed), 'unique_receipts': len(seen), 'last_index': index,
            'evidence_commit': commit, 'receipt_path': receipt_path, 'queue_contract_sha256': digest(contract),
            'receipt_keys': sorted(seen),
            'cases': [{'id': c, 'state': ('fixture-only' if reg['fixture'] else 'verified') if c in passed else 'pending',
                       'evidence_locator': latest[c]['evidence_sha256'] if c in passed else None} for c in cases]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('freeze', 'verify', 'open-holdout', 'view', 'examples'))
    for name in ('metadata', 'references', 'sha256', 'queue', 'repo', 'evidence-commit', 'receipt-path', 'selection-sha256', 'anchor-sha256'):
        parser.add_argument('--' + name)
    parser.add_argument('--fixture', action='store_true', help='Explicit throwaway root only; never real campaign evidence')
    args = parser.parse_args(argv)
    try:
        if args.action == 'examples':
            result = generate(b'A-144-public-examples-only-seed-00', protocol())['examples']
        else:
            root = Path(os.environ['ARCADE_A144_PROOF_ROOT']).resolve(strict=True)
            require(root.is_dir())
            if args.action == 'freeze':
                result = freeze(root, load(args.metadata), load(args.references), load(args.queue), args.repo, fixture=args.fixture)
            elif args.action == 'open-holdout':
                result = open_holdout(root, args.sha256, args.selection_sha256)
            elif args.action == 'view':
                result = view(root, args.sha256, load(args.queue), args.repo, args.evidence_commit, args.receipt_path, args.anchor_sha256)
            else:
                verify(root, args.sha256)
                result = {'study': 'A-144', 'registration': 'verified', 'generation_attempts': 0}
        print(encoded(result).decode())
        return 0
    except (OSError, ValueError, TypeError, LookupError, AttributeError, subprocess.SubprocessError):
        print('{"error":"Registration refused; inspect restricted operator inputs."}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
