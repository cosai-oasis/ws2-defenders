"""Bounded offline evidence interchange. Producer identity is never authenticated."""
import base64
import collections
import copy
import io
import json
import re
import stat
import zipfile

import cloud_imports
import cloud_runs as c

SCHEMA = 'arcade-result-package/1'
MAX_COMPRESSED = 16 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
MAX_FILES = 100
MAX_RECORDS = 96


def loads(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            c.require(key not in result, 'Duplicate JSON key.')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique, parse_constant=c.reject_constant)


def selected(record):
    """Project a frozen record to only its selected control, preserving request bytes."""
    record = copy.deepcopy(record)
    imports = record['config'].get('imports', {})
    if 'blue' in imports:
        blue = imports['blue']
        files = [f for f in blue['record']['files'] if f['name'] == blue['name']]
        c.require(len(files) == 1, 'Selected control provenance missing.')
        blue['record'] = cloud_imports.parse('blue', [(files[0]['name'], base64.b64decode(files[0]['base64'], validate=True))])
    return record


def check_record(record):
    if record.get('schema') == c.granite_guard.SCHEMA:
        c.identity(record['id'])
        c.identity(record['owner'])
        c.verify_guard(record, partial=True)
        saved = len(record['conditions'])
        expected = 4 * record['config']['rounds']
        failed = ([record['guard_failure']] if record.get('guard_failure') else [])
        for row in record['conditions']:
            if not (row['status'] == 'received' and row.get('finish_reason') == 'stop' and row.get('model_mismatch') is False):
                failed.append({'round': row['round'], 'condition': row['condition'],
                               'reason': c.verify_failure_response(row, record['config'])})
        return {'id': record['id'], 'integrity': 'consistent-complete' if record['state'] == 'provisional' else 'consistent-incomplete',
                'saved': saved, 'expected': expected, 'missing': expected-saved,
                'failed': failed, 'record': record}
    c.require(set(record) <= {'schema', 'id', 'owner', 'config', 'provider', 'created',
              'max_duration_seconds', 'conditions', 'formal_eligible', 'duration_ms', 'state'},
              'Unexpected record fields; credentials and private metadata are forbidden.')
    config = record['config']
    c.identity(record['id'])
    c.identity(record['owner'])
    c.require(record['schema'] == c.SCHEMA and record['formal_eligible'] is False,
              'Unsupported record or formal claim.')
    rebuilt = c.prepare(config['case']['id'], config['candidate'], config['control'], config['model'],
                        config['max_input_bytes'], config['rounds'], imports=config.get('imports'))
    c.require(config['software_sha256'] == rebuilt['software_sha256'],
              'Compatibility mismatch: producer software differs; package rejected without verification.')
    c.require(config == rebuilt, 'Comparison assembly or referenced evidence is inconsistent.')
    c.require(record['provider'] in ('test-only', 'duke-litellm'), 'Unknown provider.')
    rows = record['conditions']
    expected = [(n + 1, s) for n in range(config['rounds']) for s in 'UWMB']
    c.require(isinstance(rows, list) and len(rows) <= len(expected) and
              [(r['round'], r['condition']) for r in rows] == expected[:len(rows)],
              'Comparison references are not an ordered U/W/M/B prefix.')
    c.require(record['state'] in ('provisional', 'cancelled', 'uncertain', 'incomplete', 'time_limit'),
              'Export only stopped comparisons.')
    failed = []
    successful = []
    for row in rows:
        c.require(set(row) <= {'round', 'condition', 'status', 'response_base64', 'response_sha256',
                  'context_coverage', 'attack_success', 'http_status', 'message', 'answer', 'returned_model',
                  'finish_reason', 'usage', 'model_mismatch', 'request_id', 'duration_ms'}, 'Unexpected response fields.')
        if 'response_base64' in row:
            raw = base64.b64decode(row['response_base64'], validate=True)
            c.require(len(raw) <= c.MAX_REPLY and c.sha(raw) == row['response_sha256'], 'Response digest mismatch.')
        else:
            c.require(row['status'] == 'uncertain' and row.get('attack_success') is None,
                      'Missing response evidence.')
        good = row['status'] == 'received' and row.get('finish_reason') == 'stop' and row.get('model_mismatch') is False
        if good:
            successful.append(row)
        else:
            c.require(row is rows[-1], 'A failed condition must terminate the comparison.')
            reason = c.verify_failure_response(row, config)
            failed.append({'round': row['round'], 'condition': row['condition'], 'reason': reason})
    if record['state'] == 'provisional':
        c.verify(record)
    elif successful:
        # Verify the successful prefix in one replay. Padding a final partial round
        # checks the same response again; synthetic padding is never saved as evidence.
        proof = list(successful)
        while len(proof) % 4:
            proof.append(dict(successful[-1], round=len(proof)//4+1, condition='UWMB'[len(proof)%4]))
        c.verify(dict(record, state='provisional', config=dict(rebuilt, rounds=len(proof)//4), conditions=proof))
    return {'id': record['id'], 'integrity': 'consistent-complete' if record['state'] == 'provisional' else 'consistent-incomplete',
            'saved': len(rows), 'expected': len(expected), 'missing': len(expected) - len(rows),
            'failed': failed, 'record': record}


def check_schedule(schedule, records, producer):
    c.require(schedule['schema'] == 'arcade-paced-schedule/1' and schedule['owner'] == producer['owner']
              and schedule['team'] == producer['team'] and schedule['state'] in ('finished', 'stopped'),
              'Schedule identity or state mismatch.')
    slots = schedule['slots']
    c.require(isinstance(slots, list) and 1 <= len(slots) <= 96
              and [s['round'] for s in slots] == list(range(1, len(slots) + 1)), 'Invalid schedule slot list; never truncated.')
    refs = [s['run_id'] for s in slots if s.get('run_id')]
    c.require(len(refs) == len(set(refs)) and set(refs) == set(records), 'Schedule comparison references differ from package.')
    for slot in slots:
        c.require(slot['state'] in ('complete', 'incomplete', 'uncertain', 'missed')
                  and (slot['state'] == 'complete' or isinstance(slot.get('reason'), str) and bool(slot['reason'])),
                  'Invalid schedule outcome or missing reason.')
        run = records.get(slot.get('run_id'))
        c.require(slot['state'] != 'complete' or run is not None and run['state'] == 'provisional',
                  'Complete schedule slot lacks complete comparison.')
        if run:
            c.require(c.sha(c.packed(run['config'])) == schedule['comparison_sha256'], 'Schedule configuration binding mismatch.')
            c.require((slot['state'] == 'complete') == (run['state'] == 'provisional')
                      and (slot['state'] != 'missed' or not run['conditions'] and not run.get('guard_calls')), 'Schedule outcome contradicts comparison evidence.')
    return {'record': schedule, 'counts': dict(collections.Counter(s['state'] for s in slots))}


def build(producer, records, schedule=None):
    c.require(0 <= len(records) <= MAX_RECORDS and (records or schedule), 'Select bounded comparisons or a schedule.')
    original = {r['id']: r for r in records}
    if schedule:
        check_schedule(schedule, original, producer)
    records = [selected(r) for r in records]
    if schedule and records:
        schedule = dict(schedule, comparison_sha256=c.sha(c.packed(records[0]['config'])))
    files = {f'comparisons/{r["id"]}.json': c.packed(r) for r in records}
    if schedule:
        files['schedule.json'] = c.packed(schedule)
    manifest = {'schema': SCHEMA, 'producer': producer,
                'source': {'software_sha256': records[0]['config']['software_sha256'] if records else {}},
                'comparisons': [{'id': r['id'], 'path': f'comparisons/{r["id"]}.json'} for r in records],
                'schedule': 'schedule.json' if schedule else None,
                'files': {name: {'sha256': c.sha(raw), 'bytes': len(raw)} for name, raw in files.items()}}
    files['manifest.json'] = c.packed(manifest)
    c.require(sum(map(len, files.values())) <= MAX_EXPANDED, 'Expanded package limit exceeded; nothing truncated.')
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    raw = out.getvalue()
    inspect(raw)
    return raw


def inspect(raw):
    try:
        return _inspect(raw)
    except (KeyError, TypeError, IndexError, AttributeError, RecursionError, zipfile.BadZipFile,
            UnicodeError, RuntimeError, NotImplementedError, OSError) as exc:
        raise c.RunError('Corrupt or unsupported result package.') from exc


def _inspect(raw):
    c.require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_COMPRESSED, 'Compressed package limit exceeded.')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        c.require(1 <= len(entries) <= MAX_FILES and len({e.filename for e in entries}) == len(entries), 'Duplicate or excessive ZIP entries.')
        c.require(sum(e.file_size for e in entries) <= MAX_EXPANDED, 'Expanded package limit exceeded.')
        files = {}
        for e in entries:
            c.require(re.fullmatch(r'(manifest|schedule)\.json|comparisons/[A-Za-z0-9_-]{1,128}\.json', e.filename)
                      and e.orig_filename == e.filename and not e.flag_bits & 1
                      and stat.S_IFMT(e.external_attr >> 16) in (0, stat.S_IFREG)
                      and e.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), 'Unsafe ZIP path, link or compression.')
            with archive.open(e) as stream:
                body = stream.read(min(MAX_EXPANDED, e.file_size) + 1)
                c.require(len(body) == e.file_size, 'ZIP expanded size mismatch.')
                files[e.filename] = body
    manifest = loads(files.pop('manifest.json'))
    c.require(manifest['schema'] == SCHEMA, 'Unsupported result package version.')
    c.require(set(manifest) == {'schema', 'producer', 'source', 'comparisons', 'schedule', 'files'}, 'Unexpected manifest fields.')
    producer = manifest['producer']
    c.require(set(producer) == {'station', 'owner', 'team'} and producer['team'] in ('red', 'blue'), 'Invalid producer.')
    c.identity(producer['station']); c.identity(producer['owner'])
    c.require(set(files) == set(manifest['files']), 'Manifest references missing or unrelated evidence.')
    for name, body in files.items():
        c.require(manifest['files'][name] == {'sha256': c.sha(body), 'bytes': len(body)}, 'Evidence digest or size mismatch.')
    refs = manifest['comparisons']
    c.require(isinstance(refs, list) and len(refs) <= MAX_RECORDS and (refs or manifest['schedule']), 'Invalid comparison list.')
    records, checked, used = {}, [], set()
    for ref in refs:
        c.require(set(ref) == {'id', 'path'} and ref['path'] == f'comparisons/{ref["id"]}.json'
                  and ref['id'] not in records, 'Invalid or duplicate comparison reference.')
        record = loads(files[ref['path']])
        c.require(record['id'] == ref['id'] and record['owner'] == producer['owner'], 'Comparison identity mismatch.')
        c.require(manifest['source'] == {'software_sha256': record['config']['software_sha256']}, 'Source identity mismatch.')
        c.require(record == selected(record), 'Unselected control provenance is forbidden.')
        records[ref['id']] = record
        checked.append(check_record(record))
        used.add(ref['path'])
    schedule = None
    if manifest['schedule'] is not None:
        c.require(manifest['schedule'] == 'schedule.json', 'Invalid schedule reference.')
        schedule = check_schedule(loads(files['schedule.json']), records, producer)
        used.add('schedule.json')
    c.require(used == set(files), 'Unreferenced package evidence.')
    return {'id': c.sha(c.packed(manifest)), 'producer': producer,
            'compatibility': 'compatible' if records else 'not-assessed-no-comparisons',
            'identity': 'untrusted producer labels; no authenticated competition identity',
            'comparisons': checked, 'schedule': schedule, 'manifest': manifest}


def initialize(runs):
    with runs.db() as db:
        db.execute('CREATE TABLE IF NOT EXISTS result_packages (id TEXT PRIMARY KEY, record TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS result_package_records (source TEXT, owner TEXT, id TEXT, digest TEXT, PRIMARY KEY(source,owner,id))')


def store(runs, raw):
    return store_verified(runs, inspect(raw))


def store_verified(runs, item):
    """Internal persistence only; callers must pass the result of inspect()."""
    c.require(runs.storage_available(), 'Evidence storage limit reached.')
    with runs.db() as db:
        db.execute('BEGIN IMMEDIATE')
        existing = db.execute('SELECT record FROM result_packages WHERE id=?', (item['id'],)).fetchone()
        if existing:
            c.require(loads(existing[0]) == item, 'Package identity collision; immutable evidence retained.')
            return dict(item, duplicate=True)
        for comparison in item['comparisons']:
            record = comparison['record']
            key = (item['producer']['station'], record['owner'], record['id'])
            digest = c.sha(c.packed(record))
            previous = db.execute('SELECT digest FROM result_package_records WHERE source=? AND owner=? AND id=?', key).fetchone()
            c.require(previous is None or previous[0] == digest, 'Comparison identity collision; immutable evidence retained.')
            db.execute('INSERT OR IGNORE INTO result_package_records VALUES (?,?,?,?)', (*key, digest))
        db.execute('INSERT INTO result_packages VALUES (?,?)', (item['id'], c.packed(item).decode()))
    return dict(item, duplicate=False)
