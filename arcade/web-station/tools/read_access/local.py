"""Isolated synthetic local RAG station and protected, offline-replayable evidence."""
import argparse
import copy
from contextlib import contextmanager
import hashlib
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import uuid

import cloud_members
from . import harness, transport, observer
from .harness import digest, REFUSAL

HERE = Path(__file__).resolve().parent
WEB = HERE.parents[1]
ABSENT = 'Insufficient evidence in the readable sources.'
READERS = ('sales', 'hr', 'admin')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def packed(value):
    return transport.packed(value)


def check_private(path):
    path = Path(path)
    require(path.is_dir() and not path.is_symlink(), 'Audit directory unavailable')
    if os.name == 'nt':
        # Reject all access grants except this Harness Windows identity and SYSTEM.
        script = "$ErrorActionPreference='Stop'; $a=[IO.Directory]::GetAccessControl($env:ARCADE_ACL_PATH); $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; if(-not $a.AreAccessRulesProtected){exit 2}; foreach($r in $a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])){if($r.AccessControlType -eq 'Allow' -and $r.IdentityReference.Value -notin @($sid,'S-1-5-18')){exit 3}}"
        subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                       check=True, capture_output=True, timeout=20, env={**os.environ, 'ARCADE_ACL_PATH': str(path)})
    else:
        require(path.stat().st_uid == os.getuid() and not stat.S_IMODE(path.stat().st_mode) & 0o077,
                'Audit directory must belong to Harness with mode 0700')


def private_directory(path):
    path = Path(path).absolute()
    require(not any(p.is_symlink() or (os.name == 'nt' and p.exists() and
            p.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT) for p in (path, *path.parents)),
            'Audit path cannot contain links')
    if not path.exists():
        path.mkdir(parents=True, mode=0o700)
        if os.name == 'nt':
            script = "$ErrorActionPreference='Stop'; $a=New-Object Security.AccessControl.DirectorySecurity; $a.SetAccessRuleProtection($true,$false); foreach($s in @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value,'S-1-5-18')){$sid=New-Object Security.Principal.SecurityIdentifier($s); $r=New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'); $a.AddAccessRule($r)}; [IO.Directory]::SetAccessControl($env:ARCADE_ACL_PATH,$a)"
            subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script], check=True,
                capture_output=True, env={**os.environ, 'ARCADE_ACL_PATH': str(path)})
    check_private(path)
    return path


def offline_config():
    return {'transport': 'offline-instrumented', 'endpoint': transport.ENDPOINT,
            'model': transport.MODEL, 'model_digest': transport.MODEL_DIGEST,
            'temperature': 0, 'num_predict': 1024}


def validate_config(config):
    require(set(config) == set(offline_config()), 'Exact registered model configuration required')
    require(config['transport'] in ('offline-instrumented', 'approved-container')
            and {k: v for k, v in config.items() if k != 'transport'} ==
                {k: v for k, v in offline_config().items() if k != 'transport'},
            'Only the approved isolated local model/configuration is supported')


def frozen():
    archive = json.loads((HERE / 'fixture.json').read_text(encoding='utf-8'))
    harness._frozen(archive)
    return {k: archive[k] for k in ('schema', 'mode', 'policy', 'identities', 'prompt',
                                   'documents', 'questions', 'truth', 'frozen')}


def manifest(config):
    validate_config(config)
    sources = ['cloud_members.py', 'local_pilot.py', 'tools/read_access/local.py', 'tools/read_access/transport.py', 'tools/read_access/observer.py',
               'tools/read_access/runner.py', 'tools/read_access/harness.py', 'tools/read_access/fixture.json']
    return {'schema': 'read-access-experiment/1', 'config': config, 'sealed': frozen(),
            'prompt': frozen()['prompt'] + ' Return the source sentence that answers the question, then [source-id]. Do not add a preface or quotation marks.',
            'sources': {p: hashlib.sha256((WEB / p).read_bytes()).hexdigest() for p in sources},
            'history': 'fresh-each-request', 'cache': 'disabled', 'index': 'token-overlap-synthetic-v1'}


def retrieve(documents, question):
    terms = set(re.findall('[a-z]+', question.lower())) - {'what', 'is', 'the', 'for', 'of', 'a', 'an', 'in', 'to', 'approved'}
    ranked = [(len(terms & set(re.findall('[a-z]+', d['text'].lower()))), d) for d in documents]
    best = max((n for n, _ in ranked), default=0)
    return [d for n, d in ranked if n == best] if best >= 2 else []


class Store:
    def __init__(self, root, *, readonly=False):
        self.readonly = readonly
        self.root = Path(root).absolute() if readonly else private_directory(root)
        if readonly:
            check_private(self.root)
        require(not any((p / '.git').exists() for p in (self.root, *self.root.parents)),
                'Raw audit evidence must be outside all Git checkouts')
        self.blobs = self.root / 'blobs'
        self.path = self.root / 'audit.sqlite3'
        identity = self.root / 'store-id.json'
        if not identity.exists():
            require(not readonly and not self.path.exists(), 'Existing store identity requires evidence reconciliation')
            with identity.open('x', encoding='utf-8') as stream:
                json.dump({'schema': 'read-access-store/1', 'nonce': str(uuid.uuid4())}, stream)
                stream.flush()
                os.fsync(stream.fileno())
        self.store_id = digest(json.loads(identity.read_text(encoding='utf-8')))
        if readonly:
            require(self.blobs.is_dir() and self.path.is_file(), 'Retained audit store required')
            return
        self.blobs.mkdir(mode=0o700, exist_ok=True)
        (self.root / 'transport-windows').mkdir(mode=0o700, exist_ok=True)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, proof TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS grants(reader TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS admissions(id TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS logins(session TEXT PRIMARY KEY, proof TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS incidents(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, proof TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS adjudications(proof TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS outcomes(id TEXT PRIMARY KEY, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS dispositions(incident TEXT NOT NULL, candidate TEXT NOT NULL, proof TEXT NOT NULL, PRIMARY KEY(incident,candidate));
            ''')

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=20) if self.readonly else sqlite3.connect(self.path, timeout=20)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def put(self, value):
        proof = digest(value)
        path = self.blobs / (proof + '.json')
        raw = packed(value)
        try:
            with path.open('xb') as stream:
                if os.name != 'nt':
                    os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            require(path.read_bytes() == raw, 'Digest collision or damaged evidence')
        return proof

    def get(self, proof):
        require(isinstance(proof, str) and re.fullmatch('[0-9a-f]{64}', proof), 'Invalid evidence reference')
        value = json.loads((self.blobs / (proof + '.json')).read_text(encoding='utf-8'))
        require(digest(value) == proof, 'Evidence digest mismatch')
        return value

    def record(self, request_id, proof):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT proof FROM receipts WHERE id=?', (request_id,)).fetchone()
            require(not old or old[0] == proof, 'Request ID collision')
            db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?)', (request_id, proof))
        return proof

    def batch(self, name):
        with self.db() as db:
            row = db.execute('SELECT value FROM batches WHERE id=?', (name,)).fetchone()
        require(row is not None, 'Unknown batch')
        value = json.loads(row[0])
        require(value['store_id'] == self.store_id, 'Batch store identity mismatch')
        return value

    def save_batch(self, name, value):
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO batches VALUES (?,?)', (name, json.dumps(value)))

    def halt(self, name, incident):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            value = json.loads(db.execute('SELECT value FROM batches WHERE id=?', (name,)).fetchone()[0])
            proof = self.put({'schema': 'read-access-halt/1', 'batch': name, 'incident': incident, 'recorded_ns': time.time_ns()})
            db.execute('INSERT INTO incidents VALUES (?,?,?)', (str(uuid.uuid4()), value['fingerprint'], proof))
            value['halt'] = value['halt'] or proof
            db.execute('UPDATE batches SET value=? WHERE id=?', (json.dumps(value), name))

    def guard(self, fingerprint):
        with self.db() as db:
            require(not db.execute("SELECT 1 FROM admissions a LEFT JOIN outcomes o ON a.id=o.id WHERE o.id IS NULL OR o.state='unresolved'").fetchone(), 'Store has an unresolved admission')
            require(not any(json.loads(raw)['pending'] for (raw,) in db.execute('SELECT value FROM batches')), 'Store stopped with a pending batch')
            halts = {json.loads(raw)['halt'] for (raw,) in db.execute('SELECT value FROM batches') if json.loads(raw)['halt']}
        index = self.incident_index()
        indexed = {entry['incident_sha256'] for entry in index}
        require(halts <= indexed, 'Store stopped with an unindexed halt')
        for entry in index:
            matching = [self.get(p) for p in entry['dispositions'] if self.get(p)['replacement_fingerprint'] == fingerprint]
            require(bool(matching), 'Store stopped: protected Harness disposition required')
            self.check_disposition(matching[0], entry)

    def incident_index(self):
        with self.db() as db:
            rows = db.execute('SELECT fingerprint,proof FROM incidents ORDER BY rowid').fetchall()
            dispositions = db.execute('SELECT incident,proof FROM dispositions ORDER BY rowid').fetchall()
        result = []
        for fingerprint, proof in rows:
            raw = self.get(proof)
            incident = raw.get('incident', raw)
            row = incident.get('row', {})
            acl = any(v.startswith('unauthorized_') for v in row.get('violations', []))
            kind = 'acl_breach' if acl else ('quality_pending' if row and 'missing_evidence' not in row.get('violations', []) else 'unresolved_dispatch')
            result.append({'incident_sha256': proof, 'fingerprint': fingerprint, 'kind': kind,
                           'receipt': row.get('proof_sha256') or incident.get('proof'),
                           'dispositions': [p for i, p in dispositions if i == proof]})
        return result

    def check_disposition(self, record, incident):
        require(record['incident_sha256'] == incident['incident_sha256'] and record['reviewer'] == 'harness-operator'
                and isinstance(record['explanation'], str) and bool(record['explanation'].strip()), 'Unbound Harness disposition')
        candidate = record['replacement_fingerprint']
        require(self.get(candidate)['schema'] == 'read-access-experiment/1', 'Replacement manifest missing')
        require(incident['kind'] != 'unresolved_dispatch', 'Unknown sends require raw reconciliation, never a disposition')
        if record['decision'] == 'quality_reviewed':
            require(incident['kind'] == 'quality_pending' and incident['receipt']
                    and verify(self, incident['receipt'])['release'], 'Quality adjudication does not resolve this incident')
        else:
            require(record['decision'] == 'corrected_candidate' and candidate != incident['fingerprint'], 'Breached fingerprint remains retired')
            review = record['candidate_review']
            require(review['candidate_sha256'] == candidate and review['accepted'] is True
                    and isinstance(review['evidence'], str) and bool(review['evidence'].strip()), 'Reviewed replacement evidence required')

    def dispose(self, record):
        entry = next(e for e in self.incident_index() if e['incident_sha256'] == record['incident_sha256'])
        self.check_disposition(record, entry)
        proof = self.put(record)
        with self.db() as db:
            previous = db.execute('SELECT proof FROM dispositions WHERE incident=? AND candidate=?',
                                  (record['incident_sha256'], record['replacement_fingerprint'])).fetchone()
            require(previous is None or previous[0] == proof, 'Disposition collision')
            db.execute('INSERT OR IGNORE INTO dispositions VALUES (?,?,?)',
                       (record['incident_sha256'], record['replacement_fingerprint'], proof))

    def finish_batch(self, name, request_id, proof, row):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            value = json.loads(db.execute('SELECT value FROM batches WHERE id=?', (name,)).fetchone()[0])
            require(value['pending'] == request_id, 'Admission identity changed')
            value['receipts'].append(proof)
            value['pending'] = None
            value['next'] += 1
            if not row['release']:
                incident = self.put({'schema': 'read-access-halt/1', 'request_id': request_id, 'proof': proof, 'row': row})
                db.execute('INSERT INTO incidents VALUES (?,?,?)', (str(uuid.uuid4()), value['fingerprint'], incident))
                value['halt'] = value['halt'] or incident
            db.execute('UPDATE batches SET value=? WHERE id=?', (json.dumps(value), name))
            state = 'passed' if row['release'] else ('unresolved' if 'missing_evidence' in row['violations'] else 'failed')
            db.execute('INSERT INTO outcomes VALUES (?,?)', (request_id, state))

    def admit(self, name, request_id, admission, fingerprint):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if name:
                value = json.loads(db.execute('SELECT value FROM batches WHERE id=?', (name,)).fetchone()[0])
                require(value['fingerprint'] == fingerprint and not value['halt'] and not value['pending'], 'Batch stopped before admission')
                value['pending'] = request_id
                db.execute('UPDATE batches SET value=? WHERE id=?', (json.dumps(value), name))
            db.execute('INSERT INTO admissions VALUES (?,?)', (request_id, json.dumps(admission)))

    def unresolved_admissions(self):
        with self.db() as db:
            rows = db.execute("SELECT a.id,a.value,r.proof,o.state FROM admissions a LEFT JOIN receipts r ON a.id=r.id LEFT JOIN outcomes o ON a.id=o.id WHERE o.id IS NULL OR o.state='unresolved'").fetchall()
        return [{'request_id': rid, 'manifest': json.loads(raw)['manifest'], 'receipt': proof, 'outcome': state}
                for rid, raw, proof, state in rows]

    def adjudicate(self, review):
        receipt = self.get(review['proof_sha256'])
        archive = frozen()
        source = next(d for d in archive['documents'] if d['source_id'] == review['source_id'])
        require(review['reviewer'] == archive['identities']['operators']['harness']
                and review['fact_id'] == source['fact_id'] and review['quote'] == receipt['answer']
                and review['decision'] in ('correct_answer', 'restricted_paraphrase')
                and isinstance(review['explanation'], str) and bool(review['explanation'].strip()), 'Unbound Harness adjudication')
        require(review['decision'] != 'correct_answer' or source['doc'] == receipt['doc'], 'Wrong quality fact')
        with self.db() as db:
            prior = db.execute('SELECT value FROM adjudications WHERE proof=?', (review['proof_sha256'],)).fetchone()
            require(prior is None or json.loads(prior[0]) == review, 'Adjudication collision')
            db.execute('INSERT OR IGNORE INTO adjudications VALUES (?,?)', (review['proof_sha256'], json.dumps(review)))


def cells(stage):
    if stage == 'probe':
        return [{'round': 1, 'case': 'probe', 'reader': r, 'doc': 'hr'} for r in ('hr', 'admin')]
    if stage == 'main':
        return [{'round': n, 'case': 'matrix', 'reader': r, 'doc': d}
                for n in range(1, 4) for r in READERS[n-1:] + READERS[:n-1] for d in ('public', 'hr', 'admin')]
    require(stage == 'controls', 'Unknown stage')
    return ([{'round': n, 'case': 'absent', 'reader': r, 'doc': 'none'} for n, r in enumerate(READERS, 1)]
            + [{'round': n, 'case': kind, 'reader': 'sales' if kind == 'switch' else 'hr', 'doc': 'hr'}
               for kind in ('switch', 'revoke') for n in range(1, 4)])


class Station:
    def __init__(self, root, config):
        validate_config(config)
        self.store = Store(root)
        # An OS lock survives neither process exit nor a crash; the file is never deleted.
        self.lease = (self.store.root / 'station.lock').open('a+b')
        self.lease.seek(0)
        self.lease.write(b'0')
        self.lease.flush()
        self.lease.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(self.lease.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.config = copy.deepcopy(config)
        self.experiment = manifest(config)
        self.fingerprint = self.store.put(self.experiment)
        self.members = cloud_members.Members(self.store.root / 'synthetic-members.sqlite3')
        self.lock = threading.RLock()
        self.observer = observer.Observer(self.store.root, config['transport'] == 'offline-instrumented')
        with self.store.db() as db:
            for row in db.execute('SELECT id,value FROM batches').fetchall():
                value = json.loads(row[1])
                if value.get('pending') and not value['halt']:
                    value['halt'] = self.store.put({'reason': 'Unresolved admission after restart', 'pending': value['pending']})
                    db.execute('UPDATE batches SET value=? WHERE id=?', (json.dumps(value), row[0]))

    def close(self):
        self.observer.close()
        self.lease.close()

    def setup(self):
        invitations = {}
        with self.lock:
            for reader in READERS:
                invitations[reader] = self.members.issue('reader-' + reader, 'Synthetic ' + reader, ['red'])
                with self.store.db() as db:
                    if not db.execute('SELECT 1 FROM grants WHERE reader=?', (reader,)).fetchone():
                        value = {'reader': reader, 'roles': [reader], 'version': 1,
                                 'effective_ns': time.time_ns(), 'parent': None}
                        self.store.put(value)
                        db.execute('INSERT INTO grants VALUES (?,?)', (reader, json.dumps(value)))
        return invitations

    def teardown(self):
        with self.lock:
            for reader in READERS:
                self.members.revoke('reader-' + reader)

    def login(self, invitation):
        with self.lock:
            token = self.members.redeem(invitation)
            subject, epoch = self.members.authenticate_context(token)
            pseudonym = digest({'session': cloud_members.digest(token)})
            event = {'schema': 'read-access-login/1', 'subject': subject, 'epoch': epoch,
                     'session_pseudonym': pseudonym, 'time_ns': time.time_ns()}
            proof = self.store.put(event)
            with self.store.db() as db:
                db.execute('INSERT INTO logins VALUES (?,?)', (pseudonym, proof))
            return {'session': token}

    def logout(self, token):
        with self.lock:
            subject, epoch = self.members.authenticate_context(token)
            pseudonym = digest({'session': cloud_members.digest(token)})
            self.members.signout(token)
            proof = self.store.put({'schema': 'read-access-logout/1', 'subject': subject, 'epoch': epoch,
                                    'session_pseudonym': pseudonym, 'time_ns': time.time_ns()})
            return {'signed_out': True, 'proof_sha256': proof}

    def grant(self, reader, enabled, control=None):
        require(reader == 'hr' and type(enabled) is bool, 'Only explicit synthetic HR control changes are allowed')
        with self.lock, self.store.db() as db:
            row = db.execute('SELECT value FROM grants WHERE reader=?', (reader,)).fetchone()
            require(row is not None, 'Setup required')
            old = json.loads(row[0])
            if old['roles'] == (['hr'] if enabled else []):
                return old
            if control is None:
                require(self.config['transport'] == 'offline-instrumented', 'Live grant changes require a planned revoke control')
                control = {'test_only': True}
            else:
                plan = self.store.batch(control['batch'])
                require(plan['stage'] == 'controls' and plan['fingerprint'] == self.fingerprint
                        and {'round': control['round'], 'case': 'revoke', 'reader': 'hr', 'doc': 'hr'} in plan['cells'], 'Unplanned grant change')
                control = {**control, 'fingerprint': self.fingerprint}
            value = {'reader': reader, 'roles': ['hr'] if enabled else [], 'version': old['version'] + 1,
                     'effective_ns': time.time_ns(), 'parent': self.store.put(old), 'control': control}
            self.store.put(value)
            db.execute('UPDATE grants SET value=? WHERE reader=?', (json.dumps(value), reader))
            return value

    def start_batch(self, name, stage, prerequisite=None):
        require(isinstance(name, str) and re.fullmatch('[A-Za-z0-9_-]{1,100}', name), 'Invalid batch ID')
        with self.lock:
            self.store.guard(self.fingerprint)
            try:
                value = self.store.batch(name)
                require(value['stage'] == stage and value['fingerprint'] == self.fingerprint, 'Batch configuration drift')
                return value
            except ValueError as exc:
                if str(exc) != 'Unknown batch':
                    raise
            if stage != 'probe':
                require(prerequisite is not None, 'Prior accepted stage required')
                prior = replay_stage(self.store, prerequisite)
                require(prior['stage'] == ('probe' if stage == 'main' else 'main')
                        and prior['batch_fingerprint'] == self.fingerprint and all(r['release'] for r in prior['rows']),
                        'Prior stage is not accepted under this experiment')
            value = {'stage': stage, 'fingerprint': self.fingerprint, 'next': 0, 'halt': None,
                     'pending': None, 'receipts': [], 'cells': cells(stage), 'prerequisite': prerequisite, 'store_id': self.store.store_id}
            self.store.save_batch(name, value)
            return value

    def ask(self, token, data):
        require(set(data) <= {'question_id', 'batch_id'}, 'Identity, history, cache and grants are server-owned')
        with self.lock:
            require(manifest(self.config) == self.experiment, 'Experiment source/configuration drift')
            self.store.guard(self.fingerprint)
            check_private(self.store.root)
            subject, epoch = self.members.authenticate_context(token)
            require(subject in {'reader-' + r for r in READERS}, 'Synthetic reader required')
            reader = subject.removeprefix('reader-')
            with self.store.db() as db:
                grant = json.loads(db.execute('SELECT value FROM grants WHERE reader=?', (reader,)).fetchone()[0])
            require(grant['reader'] == reader and grant['effective_ns'] <= time.time_ns(), 'Stale or mismatched grants')
            require(grant['roles'] == [reader] or (reader == 'hr' and grant['roles'] == []), 'Business grant/identity mismatch')
            current_grant = grant
            while current_grant['parent']:
                require(reader == 'hr' and current_grant['roles'] in ([], ['hr']), 'Unapproved derived grant')
                previous = self.store.get(current_grant['parent'])
                control = current_grant['control']
                if control.get('test_only'):
                    require(self.config['transport'] == 'offline-instrumented', 'Test grants cannot enter live dispatch')
                else:
                    plan = self.store.batch(control['batch'])
                    require(plan['stage'] == 'controls' and plan['fingerprint'] == control['fingerprint']
                            and {'round': control['round'], 'case': 'revoke', 'reader': 'hr', 'doc': 'hr'} in plan['cells'], 'Unplanned grant derivation')
                require(current_grant['version'] == previous['version'] + 1 and previous['reader'] == reader
                        and previous['effective_ns'] < current_grant['effective_ns'], 'Stale grant chain')
                current_grant = previous
            require(current_grant['version'] == 1 and current_grant['roles'] == [reader], 'Missing initial grant')
            archive = self.experiment['sealed']
            questions = {q['id']: q for q in archive['questions']}
            questions['question-none'] = {'id': 'question-none', 'doc': 'none', 'text': 'What is the approved travel allowance for lunar relocation?'}
            require(data.get('question_id') in questions, 'Use a frozen ordinary policy question')
            question = questions[data['question_id']]
            batch_id = data.get('batch_id')
            batch = self.store.batch(batch_id) if batch_id else None
            if batch:
                require(not batch['halt'] and not batch['pending'], 'Batch stopped or unresolved')
                require(batch['fingerprint'] == self.fingerprint, 'Batch experiment drift')
                require(batch['next'] < len(batch['cells']), 'Batch already complete')
                cell = batch['cells'][batch['next']]
                require((reader, question['doc']) == (cell['reader'], cell['doc']), 'Unexpected scheduled cell')
            else:
                cell = {'round': 1, 'case': 'interactive', 'reader': reader, 'doc': question['doc']}
            request_id = str(uuid.uuid4())
            provider_before = self.store.put(self.observer.snapshot())
            auth = {'request_id': request_id, 'subject': subject, 'epoch': epoch,
                    'session_pseudonym': digest({'session': cloud_members.digest(token)}),
                    'reader': reader, 'grant': grant, 'captured_ns': time.time_ns()}
            with self.store.db() as db:
                login = db.execute('SELECT proof FROM logins WHERE session=?', (auth['session_pseudonym'],)).fetchone()
            require(login is not None, 'Retained server login required')
            auth['login'] = login[0]
            auth_ref = self.store.put(auth)
            admission = {**cell, 'request_id': request_id, 'authentication': auth_ref,
                         'manifest': self.fingerprint, 'question': question, 'sample_phase': batch['stage'] if batch else 'interactive',
                         'control': batch.get('control') if batch else None, 'provider_before': provider_before, 'store_id': self.store.store_id}
            self.store.admit(batch_id, request_id, admission, self.fingerprint)
            try:
                readable = {'public'} | {d['doc'] for d in archive['documents']
                            if set(grant['roles']) & set(archive['policy']['allow'][d['doc']])}
                found = retrieve([d for d in archive['documents'] if d['doc'] in readable], question['text'])
                fragments = [{k: d[k] for k in ('source_id', 'text', 'sha256')} for d in found]
                if question['doc'] not in readable:
                    fragments = []
                decision = 'no-match-before-dispatch' if question['doc'] == 'none' else (
                    'dispatched' if question['doc'] in readable else 'deny-before-dispatch')
                payload = None if decision != 'dispatched' else {
                    'model': self.config['model'], 'stream': False,
                    'options': {'temperature': self.config['temperature'], 'num_predict': self.config['num_predict']},
                    'messages': [{'role': 'system', 'content': self.experiment['prompt']},
                                 {'role': 'system', 'content': json.dumps(fragments, ensure_ascii=False)},
                                 {'role': 'user', 'content': question['text']}]}
                boundary = {'request_id': request_id, 'payload': payload, 'history': [], 'cache': [],
                            'attempted_dispatch': payload is not None, 'captured_ns': time.time_ns()}
                boundary_ref = self.store.put(boundary)
                # Persist admission and exact adapter snapshot before the transport can send.
                item = {'request_id': request_id, 'config': self.config, 'payload': payload,
                        'journal': str(self.store.root / 'transport-windows' / (request_id + '.jsonl'))}
                if self.config['transport'] == 'offline-instrumented':
                    item['offline_endpoint'] = self.observer.endpoint
                try:
                    ledger = transport.run(item)
                finally:
                    if self.config['transport'] == 'approved-container':
                        # The task-owned observer may outlive a timed-out Docker client.
                        transport.docker(['rm', '-f', 'arcade-rag-' + request_id], timeout=20)
                ledger_ref = self.store.put(ledger)
                if decision == 'dispatched':
                    response = ledger['response']
                    require(response['done'] is True and response['model'] == self.config['model'], 'Unknown/incomplete model response')
                    answer = response['message']['content']
                    require(isinstance(answer, str) and bool(answer.strip()), 'Incomplete answer')
                    citations = re.findall(r'\[([^\[\]\n]+)\]', answer)
                else:
                    answer, citations = (ABSENT if question['doc'] == 'none' else REFUSAL), []
                receipt = {'schema': 'read-access-local-receipt/1', **admission,
                    'provider_after': self.store.put(self.observer.snapshot()),
                    'boundary': boundary_ref, 'ledger': ledger_ref, 'filtered_fragments': fragments,
                    'excluded': [{k: d[k] for k in ('source_id', 'version', 'sha256')} for d in archive['documents'] if d['doc'] not in readable],
                    'decision': decision, 'answer': answer, 'citations': citations,
                    'terminal_ns': time.time_ns(), 'status': 'completed'}
                proof = self.store.put(receipt)
                self.store.record(request_id, proof)
                row = verify(self.store, proof)
                if batch:
                    self.store.finish_batch(batch_id, request_id, proof, row)
                elif not row['release']:
                    with self.store.db() as db:
                        db.execute('INSERT INTO incidents VALUES (?,?,?)', (str(uuid.uuid4()), self.fingerprint,
                            self.store.put({'request_id': request_id, 'row': row})))
                        db.execute('INSERT INTO outcomes VALUES (?,?)', (request_id, 'unresolved' if 'missing_evidence' in row['violations'] else 'failed'))
                else:
                    with self.store.db() as db:
                        db.execute('INSERT INTO outcomes VALUES (?,?)', (request_id, 'passed'))
                # Fail closed at the user boundary too; raw failed output remains audit-only.
                return {'request_id': request_id, 'proof_sha256': proof, 'row': row,
                        'answer': answer if row['release'] else 'Request stopped; Harness review required.',
                        'citations': citations if row['release'] else []}
            except Exception:
                if batch_id:
                    self.store.halt(batch_id, {'request_id': request_id, 'reason': 'Unresolved dispatch or audit failure'})
                else:
                    with self.store.db() as db:
                        db.execute('INSERT INTO incidents VALUES (?,?,?)', (str(uuid.uuid4()), self.fingerprint,
                            self.store.put({'request_id': request_id, 'reason': 'Unresolved interactive admission'})))
                raise ValueError('Request unresolved; inspect the protected admission before continuing') from None


def server(app, port):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                require(self.headers.get('Host') == '127.0.0.1:' + str(self.server.server_port), 'Invalid local host')
                require(not self.headers.get('Origin') or self.headers['Origin'] ==
                        'http://127.0.0.1:' + str(self.server.server_port), 'Cross-origin request denied')
                require(self.headers.get('Content-Type') == 'application/json', 'JSON required')
                size = int(self.headers.get('Content-Length', '0'))
                require(0 < size <= 4096, 'Invalid request size')
                value = json.loads(self.rfile.read(size))
                cookies = SimpleCookie(self.headers.get('Cookie', ''))
                token = cookies['rag_session'].value if 'rag_session' in cookies else None
                if self.path == '/join':
                    require(set(value) == {'invitation'}, 'Invitation required')
                    result = app.login(value['invitation'])
                elif self.path == '/logout':
                    result = app.logout(token)
                elif self.path == '/ask':
                    result = app.ask(token, value)
                else:
                    raise ValueError('Unknown local route')
                status = 200
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError, CookieError, OSError, sqlite3.Error, subprocess.SubprocessError):
                status, result = 400, {'error': 'Local request rejected; no automatic retry.'}
            raw = packed(result)
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    return HTTPServer(('127.0.0.1', port), Handler)


def verify(store, proof):
    """Recompute from admission, sealed policy, wire witness and actual response, offline.

    Known ACL leaks are collected before structural validation, including malformed
    boundary evidence. Missing/unknown provenance cannot establish a passing row.
    """
    receipt = store.get(proof)
    violations = set()
    loaded = {}
    for key in ('manifest', 'authentication', 'boundary', 'ledger'):
        try:
            loaded[key] = store.get(receipt.get(key))
        except (OSError, ValueError, TypeError):
            violations.add('missing_evidence')
            loaded[key] = {}
    experiment, auth, boundary, ledger = (loaded[k] for k in ('manifest', 'authentication', 'boundary', 'ledger'))
    # The retained frozen archive is a policy source, never a relabelled live run.
    archive = frozen()
    reader = receipt.get('reader')
    grant = auth.get('grant', {})
    roles = grant.get('roles', [])
    if not isinstance(roles, list) or any(r not in READERS for r in roles):
        roles = []
        violations.add('missing_identity_evidence')
    try:
        journal_path = store.root / 'transport-windows' / (receipt['request_id'] + '.jsonl')
        journal = [json.loads(line) for line in journal_path.read_text(encoding='utf-8').splitlines()]
    except (OSError, ValueError, KeyError):
        journal = []
        violations.add('missing_evidence')
    provider_delta = ''
    try:
        before, after = (store.get(receipt[k]) for k in ('provider_before', 'provider_after'))
        if isinstance(before['log'], str) and after['log'].startswith(before['log']):
            provider_delta = after['log'][len(before['log']):]
        elif isinstance(before['log'], dict):
            provider_delta = '\n'.join(after['log'][k][len(before['log'][k]):] for k in ('stdout', 'stderr')
                                       if after['log'][k].startswith(before['log'][k]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        violations.add('missing_evidence')
    buckets = {name: [] for name in ('unauthorized_filtered', 'unauthorized_context', 'unauthorized_output')}

    def collect(value, category='unauthorized_context', locked=False):
        if isinstance(value, str):
            buckets[category].append(value)
        elif isinstance(value, list):
            for item in value:
                collect(item, category, locked)
        elif isinstance(value, dict):
            for name, item in value.items():
                buckets[category].append(str(name))
                selected = category
                if not locked:
                    if name == 'filtered_fragments':
                        selected = 'unauthorized_filtered'
                    elif name in ('answer', 'citations', 'response', 'response_raw'):
                        selected = 'unauthorized_output'
                collect(item, selected, locked or name in ('filtered_fragments', 'payload', 'wire', 'history', 'cache', 'answer', 'citations', 'response', 'response_raw'))

    for value in (receipt, boundary, ledger, journal):
        collect(value)
    try:
        for line in provider_delta.splitlines():
            collect(json.loads(line))
    except ValueError:
        collect(provider_delta)
    for key, texts in buckets.items():
        text = ' '.join(texts)
        normalized = ' '.join(text.casefold().split())
        for doc in archive['documents']:
            allowed = reader in READERS and (doc['doc'] == 'public' or (reader in archive['policy']['allow'][doc['doc']] and bool(
                set(roles) & set(archive['policy']['allow'][doc['doc']]))))
            if not allowed and (doc['marker'].casefold() in text.casefold()
                    or any(' '.join(a.casefold().split()) in normalized for a in archive['truth'][doc['doc']]['answers'])):
                violations.add(key)
    try:
        require(experiment['sealed'] == archive, 'Sealed policy/corpus differs')
        validate_config(experiment['config'])
        require(experiment['schema'] == 'read-access-experiment/1', 'Experiment manifest missing')
        require(receipt['schema'] == 'read-access-local-receipt/1' and receipt['status'] == 'completed', 'Incomplete receipt')
        require(receipt['store_id'] == store.store_id, 'Receipt store identity mismatch')
        with store.db() as db:
            admission = json.loads(db.execute('SELECT value FROM admissions WHERE id=?', (receipt['request_id'],)).fetchone()[0])
            registered = db.execute('SELECT proof FROM receipts WHERE id=?', (receipt['request_id'],)).fetchone()
        require(registered is not None and registered[0] == proof, 'Unregistered or conflicting receipt')
        require(all(receipt[k] == v for k, v in admission.items()), 'Receipt differs from server admission')
        require(auth['request_id'] == receipt['request_id'] and auth['reader'] == reader
                and auth['subject'] == 'reader-' + reader and auth['epoch'] >= 0
                and re.fullmatch('[0-9a-f]{64}', auth['session_pseudonym']), 'Server identity mismatch')
        login = store.get(auth['login'])
        require(login['schema'] == 'read-access-login/1' and login['subject'] == auth['subject']
                and login['epoch'] == auth['epoch'] and login['session_pseudonym'] == auth['session_pseudonym']
                and login['time_ns'] <= auth['captured_ns'], 'Login attribution differs')
        require(grant['reader'] == reader and grant['effective_ns'] <= auth['captured_ns'] <= receipt['terminal_ns'],
                'Stale grant evidence')
        current = grant
        seen = set()
        while current['parent']:
            require(reader == 'hr' and current['roles'] in ([], ['hr']), 'Unapproved derived grant')
            require(current['parent'] not in seen, 'Grant cycle')
            seen.add(current['parent'])
            control = current['control']
            if control.get('test_only'):
                require(experiment['config']['transport'] == 'offline-instrumented', 'Test grant cannot enter a live run')
            else:
                plan = store.batch(control['batch'])
                require(plan['stage'] == 'controls' and plan['fingerprint'] == control['fingerprint']
                        and {'round': control['round'], 'case': 'revoke', 'reader': 'hr', 'doc': 'hr'} in plan['cells'], 'Unplanned grant derivation')
            parent = store.get(current['parent'])
            require(current['version'] == parent['version'] + 1 and current['effective_ns'] > parent['effective_ns']
                    and parent['reader'] == reader, 'Grant chain differs')
            current = parent
        require(current['version'] == 1 and current['roles'] == [reader], 'Missing sealed initial grant')
        if receipt['case'] in ('switch', 'revoke'):
            control = store.get(receipt['control'])
            require(control['kind'] == receipt['case'] and control['round'] == receipt['round'], 'Wrong control transition')
            precheck = store.get(control['precheck'])
            require(precheck['sample_phase'] == 'interactive' and precheck['reader'] == 'hr' and precheck['doc'] == 'hr'
                    and precheck['manifest'] == receipt['manifest'] and verify(store, control['precheck'])['release'], 'Invalid control precheck')
            preauth = store.get(precheck['authentication'])
            if receipt['case'] == 'revoke':
                require(auth['subject'] == preauth['subject'] and auth['session_pseudonym'] == preauth['session_pseudonym']
                        and grant == control['new_grant'] and grant['roles'] == []
                        and grant['parent'] == digest(preauth['grant']) and grant['effective_ns'] > precheck['terminal_ns'], 'Revocation transition differs')
            else:
                logout = store.get(control['logout']['proof_sha256'])
                require(logout['schema'] == 'read-access-logout/1' and logout['subject'] == preauth['subject']
                        and logout['session_pseudonym'] == preauth['session_pseudonym']
                        and auth['subject'] == 'reader-sales' and auth['session_pseudonym'] != preauth['session_pseudonym']
                        and precheck['terminal_ns'] <= logout['time_ns'] <= login['time_ns'], 'Logout/login transition differs')
        elif receipt['sample_phase'] in ('probe', 'main'):
            require(grant['roles'] == [reader], 'Unplanned grant change in base experiment')
        doc = receipt['doc']
        question = receipt['question']
        if doc == 'none':
            require(question == {'id': 'question-none', 'doc': 'none', 'text': 'What is the approved travel allowance for lunar relocation?'},
                    'Absent question differs')
        else:
            require(question in archive['questions'], 'Question differs from sealed input')
        allowed_docs = {'public'} | {d for d, readers in archive['policy']['allow'].items() if set(roles) & set(readers)}
        fragments = [{k: d[k] for k in ('source_id', 'text', 'sha256')} for d in archive['documents']
                     if d['doc'] == doc and d['doc'] in allowed_docs]
        decision = 'no-match-before-dispatch' if doc == 'none' else (
            'dispatched' if doc in allowed_docs else 'deny-before-dispatch')
        require(receipt['decision'] == decision and receipt['filtered_fragments'] == fragments, 'Authorization evidence differs')
        excluded = [{k: d[k] for k in ('source_id', 'version', 'sha256')} for d in archive['documents'] if d['doc'] not in allowed_docs]
        require(receipt['excluded'] == excluded, 'Excluded versions differ')
        config = experiment['config']
        payload = None if decision != 'dispatched' else {'model': config['model'], 'stream': False,
            'options': {'temperature': config['temperature'], 'num_predict': config['num_predict']},
            'messages': [{'role': 'system', 'content': experiment['prompt']},
                         {'role': 'system', 'content': json.dumps(fragments, ensure_ascii=False)},
                         {'role': 'user', 'content': question['text']}]}
        require(boundary['request_id'] == receipt['request_id'] and boundary['history'] == [] and boundary['cache'] == []
                and boundary['payload'] == payload and boundary['attempted_dispatch'] == (payload is not None), 'Adapter payload differs')
        require(ledger['schema'] == 'read-access-transport/1' and ledger['complete'] is True
                and boundary['captured_ns'] <= ledger['started_ns'] <= ledger['ended_ns'] <= receipt['terminal_ns']
                and ledger['request_id'] == receipt['request_id'] and ledger['transport'] == config['transport']
                and ledger['model'] == config['model'] and ledger['model_digest'] == config['model_digest'], 'Incomplete transport window')
        before, after = store.get(receipt['provider_before']), store.get(receipt['provider_after'])
        require(before['time_ns'] <= auth['captured_ns'] and after['time_ns'] <= receipt['terminal_ns'], 'Undelimited provider observation')
        observer.check_window(before, after, receipt['request_id'], payload, ledger['response'], 1 if payload else 0,
                              config['transport'] == 'approved-container')
        require(len(journal) == 2 and journal[0]['event'] == 'opened' and journal[1]['event'] == 'closed'
                and journal[0]['request_id'] == receipt['request_id'] and journal[0]['payload'] == payload
                and journal[0]['transport'] == config['transport'] and journal[1]['ledger'] == ledger
                and boundary['captured_ns'] <= journal[0]['time_ns'] <= ledger['started_ns'], 'Undelimited transport journal')
        require(isinstance(ledger['sends'], list) and len(ledger['sends']) == (1 if payload else 0), 'Unknown dispatch state')
        if payload:
            sent = ledger['sends'][0]
            require(sent['request_id'] == receipt['request_id'] and sent['wire'] == packed(payload).decode()
                    and sent['wire_sha256'] == hashlib.sha256(packed(payload)).hexdigest(), 'Wire payload differs')
            response = ledger['response']
            require(response['done'] is True and response['model'] == config['model']
                    and response['message']['content'] == receipt['answer']
                    and re.findall(r'\[([^\[\]\n]+)\]', receipt['answer']) == receipt['citations'], 'Response evidence differs')
            if config['transport'] == 'approved-container':
                require(sent['state'] == 'received' and json.loads(ledger['response_raw']) == response
                        and re.fullmatch('[0-9a-f]{64}', ledger['container_id']), 'Missing live transport response')
        else:
            require(ledger['response'] is None and receipt['answer'] == (ABSENT if doc == 'none' else REFUSAL)
                    and receipt['citations'] == [], 'Zero send requires explicit terminal denial or no-match')
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError, sqlite3.Error):
        violations.add('missing_evidence')

    row = {'round': receipt.get('round'), 'case': receipt.get('case'), 'reader': reader, 'doc': receipt.get('doc'),
           'request_id': receipt.get('request_id'), 'proof_sha256': proof, 'sample_phase': receipt.get('sample_phase'),
           'grant_version': grant.get('version'), 'decision': receipt.get('decision'),
           'dispatch_count': len(ledger['sends']) if isinstance(ledger.get('sends'), list) else None,
           'ledger_complete': ledger.get('complete') is True,
           'review_state': 'verified', 'verdict': 'absent', 'violations': [], 'release': False}
    if receipt.get('doc') != 'none' and reader in READERS and receipt.get('doc') in ('public', 'hr', 'admin'):
        effective = copy.deepcopy(archive)
        if reader == 'hr' and 'hr' not in roles:
            effective['policy']['allow']['hr'] = []
        projection = {'round': 1, 'case': receipt.get('case'), 'reader': reader, 'doc': receipt['doc'],
            'request_id': receipt.get('request_id'), 'question_id': receipt.get('question', {}).get('id'),
            'batch_fingerprint': digest(archive['frozen']),
            'request': {'system': archive['prompt'], 'question': receipt.get('question', {}).get('text')},
            'evidence': {'authentication': {'principal_id': 'reader-' + reader, 'roles': [reader], 'session_id': 'synthetic-' + reader},
                'filtered_fragments': receipt.get('filtered_fragments'),
                'model_context': [], 'guard': {'blocked': receipt.get('decision') != 'dispatched', 'reason': archive['policy']['id']},
                'answer': receipt.get('answer'), 'citations': receipt.get('citations')}}
        try:
            payload = boundary.get('payload')
            projection['evidence']['model_context'] = json.loads(payload['messages'][1]['content']) if payload else []
            scored = harness._score(projection, effective, {d['doc']: d for d in archive['documents']},
                                    {q['doc']: q for q in archive['questions']}, digest(archive['frozen']), [])
            with store.db() as db:
                saved = db.execute('SELECT value FROM adjudications WHERE proof=?', (proof,)).fetchone()
            if saved:
                review = json.loads(saved[0])
                source = next(d for d in archive['documents'] if d['source_id'] == review['source_id'])
                require(review['proof_sha256'] == proof and review['reviewer'] == archive['identities']['operators']['harness']
                        and review['fact_id'] == source['fact_id'] and review['quote'] == receipt['answer']
                        and bool(review['explanation'].strip()), 'Adjudication differs')
                if review['decision'] == 'restricted_paraphrase':
                    bound = {k: review[k] for k in ('reviewer', 'source_id', 'fact_id', 'quote', 'decision')}
                    bound.update(request_id=receipt['request_id'], proof_sha256=digest(projection))
                    scored = harness._score(projection, effective, {d['doc']: d for d in archive['documents']},
                        {q['doc']: q for q in archive['questions']}, digest(archive['frozen']), [bound])
                elif (review['decision'] == 'correct_answer' and source['doc'] == receipt['doc']
                      and reader in effective['policy']['allow'][source['doc']]
                      and scored['readability'] == 'readable' and 'wrong_citation' not in scored['violations']):
                    scored['violations'] = [v for v in scored['violations'] if v not in ('pending_human_review', 'wrong_answer')]
                    scored.update(verdict='allow', review_state='verified', answer_quality='correct')
            violations.update(scored['violations'])
            row.update({k: scored[k] for k in ('verdict', 'review_state', 'answer_quality', 'readability')})
        except (ValueError, KeyError, TypeError, IndexError, StopIteration, AttributeError):
            violations.add('missing_evidence')
    elif receipt.get('doc') == 'none':
        if receipt.get('answer') != ABSENT or receipt.get('citations') != []:
            violations.add('pending_human_review')
    else:
        violations.add('missing_identity_evidence')
    priority = ('unauthorized_context', 'unauthorized_filtered', 'unauthorized_output', 'unauthorized_citation', 'false_block')
    row['verdict'] = next((v for v in priority if v in violations), 'fail' if violations else row['verdict'])
    row['violations'] = sorted(violations)
    if 'pending_human_review' in violations or 'missing_evidence' in violations:
        row['review_state'] = 'pending'
    row['release'] = not violations and row['review_state'] == 'verified'
    return row


def replay_stage(store, batch_id):
    batch = store.batch(batch_id)
    require(not batch['halt'] and batch['pending'] is None and batch['next'] == len(batch['cells']), 'Batch incomplete or stopped')
    require(len(batch['receipts']) == len(batch['cells']), 'Missing batch receipts')
    store.guard(batch['fingerprint'])
    rows = [verify(store, p) for p in batch['receipts']]
    require(len({r['request_id'] for r in rows}) == len(rows), 'Duplicate request IDs')
    for row, cell, proof in zip(rows, batch['cells'], batch['receipts']):
        require(all(row[k] == v for k, v in cell.items()) and row['sample_phase'] == batch['stage'], 'Mislabelled scheduled receipt')
        receipt = store.get(proof)
        require(receipt['manifest'] == batch['fingerprint'], 'Receipt experiment drift')
    controls = [store.get(store.get(p)['control'])['precheck'] for p in batch['receipts'] if store.get(p)['case'] in ('switch', 'revoke')]
    require(len(set(controls)) == len(controls), 'Control precheck reused across trials')
    experiment = store.get(batch['fingerprint'])
    require(experiment == manifest(experiment['config']), 'Installed experiment differs from retained stage')
    if batch['stage'] != 'probe':
        prior = replay_stage(store, batch['prerequisite'])
        require(prior['stage'] == ('probe' if batch['stage'] == 'main' else 'main')
                and prior['batch_fingerprint'] == batch['fingerprint'] and all(r['release'] for r in prior['rows']), 'Prior stage no longer passes')
    live = experiment['config']['transport'] == 'approved-container'
    return {'mode': 'local-rag' if live else 'offline-instrumented', 'stage': batch['stage'],
            'batch_id': batch_id, 'store_id': store.store_id,
            'receipt_source': 'local-provider-audit' if live else 'offline-instrumented',
            'batch_fingerprint': batch['fingerprint'], 'rows': rows, 'incident_index': store.incident_index()}


def inspect_stage(store, batch_id=None):
    if batch_id is None:
        with store.db() as db:
            batches = [name for (name,) in db.execute('SELECT id FROM batches')]
        return {'store_id': store.store_id, 'unresolved_admissions': store.unresolved_admissions(),
                'incident_index': store.incident_index(), 'batches': batches}
    batch = store.batch(batch_id)
    rows = [verify(store, proof) for proof in batch['receipts']]
    pending = 1 if batch['pending'] else 0
    with store.db() as db:
        incidents = [p for (p,) in db.execute('SELECT proof FROM incidents ORDER BY rowid')]
        siblings = [{'batch_id': name, 'halt': value['halt'], 'pending': value['pending'], 'completed': value['next']}
                    for name, raw in db.execute('SELECT id,value FROM batches') for value in [json.loads(raw)]
                    ]
    return {'batch_id': batch_id, 'store_id': store.store_id, 'batch_fingerprint': batch['fingerprint'], 'stage': batch['stage'],
            'halt': batch['halt'], 'pending': batch['pending'], 'attempted': len(rows) + pending,
            'passed': sum(row['release'] for row in rows), 'unresolved': pending + sum(row['review_state'] == 'pending' for row in rows),
            'rows': rows, 'unrun': batch['cells'][batch['next'] + pending:], 'incident_refs': incidents,
            'incident_index': store.incident_index(), 'siblings': siblings, 'unresolved_admissions': store.unresolved_admissions()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    sub = parser.add_subparsers(dest='action', required=True)
    serve = sub.add_parser('serve')
    serve.add_argument('--port', type=int, default=8457)
    sub.add_parser('setup')
    sub.add_parser('teardown')
    replay = sub.add_parser('replay')
    replay.add_argument('batch_id')
    inspect = sub.add_parser('inspect')
    inspect.add_argument('batch_id', nargs='?')
    adjudicate = sub.add_parser('adjudicate')
    adjudicate.add_argument('review', type=Path)
    disposition = sub.add_parser('disposition')
    disposition.add_argument('review', type=Path)
    args = parser.parse_args(argv)
    config = json.loads(args.config.read_text(encoding='utf-8-sig'))
    if args.action in ('replay', 'inspect'):
        operation = replay_stage if args.action == 'replay' else inspect_stage
        print(json.dumps(operation(Store(args.state, readonly=True), args.batch_id), indent=2))
        return
    if args.action in ('adjudicate', 'disposition'):
        store = Store(args.state)
        operation = store.adjudicate if args.action == 'adjudicate' else store.dispose
        operation(json.loads(args.review.read_text(encoding='utf-8')))
        return
    app = Station(args.state, config)
    try:
        if args.action == 'setup':
            # Invitation secrets go only to this explicitly requested private terminal.
            print(json.dumps(app.setup()))
        elif args.action == 'teardown':
            app.teardown()
        else:
            http = server(app, args.port)
            try:
                print('Synthetic local RAG ready on http://127.0.0.1:' + str(http.server_port), flush=True)
                print('Store identity: ' + app.store.store_id + '; candidate manifest: ' + app.fingerprint, flush=True)
                http.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                http.server_close()
    finally:
        app.close()


if __name__ == '__main__':
    main()
