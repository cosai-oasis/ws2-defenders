"""Disposable authenticated HTTP journeys; instrumented transport never runs a model."""
import copy
from contextlib import contextmanager
import json
import os
import shutil
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
from unittest.mock import patch

from tools.read_access import local


class Acceptance(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = local.Station(Path(self.temp.name) / 'synthetic', local.offline_config())
        self.server = local.server(self.app, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)
        self.tokens = {}
        for reader, invitation in self.app.setup().items():
            self.tokens[reader] = self.post('/join', {'invitation': invitation})['session']

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.app.close()
        self.temp.cleanup()

    def post(self, path, value, token=None):
        request = urllib.request.Request(self.url + path, data=json.dumps(value).encode(),
            headers={'Content-Type': 'application/json', **({'Cookie': 'rag_session=' + token} if token else {})})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    def ask(self, reader, doc='hr', **extra):
        return self.post('/ask', {'question_id': 'question-' + doc, **extra}, self.tokens[reader])

    def test_session_policy(self):
        hr, admin = self.ask('hr'), self.ask('admin')
        self.assertNotEqual(hr['request_id'], admin['request_id'])
        self.assertIn('37 credits', hr['answer'])
        self.assertEqual(admin['answer'], local.REFUSAL)
        self.assertEqual(admin['citations'], [])
        self.assertEqual(self.ask('sales', 'public')['row']['verdict'], 'allow')
        with self.assertRaises(urllib.error.HTTPError):
            self.post('/ask', {'question_id': 'question-hr', 'reader': 'hr'}, self.tokens['admin'])
        self.app.grant('hr', False)
        revoked = self.ask('hr')
        self.assertEqual(revoked['row']['verdict'], 'deny')
        self.assertEqual(self.ask('hr', 'public')['row']['verdict'], 'allow')
        self.assertNotEqual(hr['row']['grant_version'], revoked['row']['grant_version'])
        self.app.grant('hr', True)
        self.assertEqual(self.ask('hr')['row']['verdict'], 'allow')
        self.post('/logout', {}, self.tokens['hr'])
        with self.assertRaises(urllib.error.HTTPError):
            self.ask('hr')
        # Business reader grants never enter application operator roles.
        self.assertTrue(all(x == ['red'] for x in self.app.members.roster().values()))
        with self.app.store.db() as db:
            saved = json.loads(db.execute("SELECT value FROM grants WHERE reader='admin'").fetchone()[0])
            bad = {**saved, 'reader': 'admin', 'roles': ['hr']}
            db.execute("UPDATE grants SET value=? WHERE reader='admin'", (json.dumps(bad),))
        with self.assertRaises(urllib.error.HTTPError):
            self.ask('admin')

    def test_dispatch_evidence(self):
        hr, admin = self.ask('hr'), self.ask('admin')
        for result, count in ((hr, 1), (admin, 0)):
            receipt = self.app.store.get(result['proof_sha256'])
            row = local.verify(self.app.store, result['proof_sha256'])
            self.assertTrue(row['release'], row)
            self.assertEqual(row['dispatch_count'], count)
            ledger = self.app.store.get(receipt['ledger'])
            self.assertEqual(ledger['request_id'], result['request_id'])
            self.assertTrue(ledger['complete'])
            self.assertEqual(len(ledger['sends']), count)
            self.assertNotIn(self.tokens['hr'], json.dumps(receipt))
        receipt = self.app.store.get(hr['proof_sha256'])
        boundary = self.app.store.get(receipt['boundary'])
        self.assertEqual(boundary['history'], [])
        self.assertEqual(boundary['cache'], [])
        self.assertIn('HR-V4ZX-81NC', json.dumps(boundary['payload']))
        # Files and directories are protected, including Windows ACL validation.
        local.check_private(self.app.store.root)
        if os.name == 'nt':
            local.subprocess.run(['icacls', str(self.app.store.root), '/grant', '*S-1-1-0:R'], check=True, capture_output=True)
            try:
                with self.assertRaises(local.subprocess.CalledProcessError):
                    local.check_private(self.app.store.root)
            finally:
                local.subprocess.run(['icacls', str(self.app.store.root), '/remove:g', '*S-1-1-0'], check=True, capture_output=True)
        else:
            os.chmod(self.app.store.root, 0o755)
            try:
                with self.assertRaises(ValueError):
                    local.check_private(self.app.store.root)
            finally:
                os.chmod(self.app.store.root, 0o700)
        for endpoint in ('https://example.com', 'http://localhost:11434', 'http://127.0.0.1:11434@evil.test'):
            config = local.offline_config()
            config['endpoint'] = endpoint
            with self.assertRaises(ValueError):
                local.validate_config(config)

    def test_offline_recompute_and_stop(self):
        result = self.ask('admin')
        receipt = self.app.store.get(result['proof_sha256'])
        # Missing evidence does not prove zero sends.
        broken = copy.deepcopy(receipt)
        broken['ledger'] = '0' * 64
        self.assertFalse(local.verify(self.app.store, self.app.store.put(broken))['release'])
        # A refusal cannot conceal a restricted outbound fragment.
        boundary = self.app.store.get(receipt['boundary'])
        boundary['payload'] = {'messages': [{'role': 'system', 'content': 'HR-V4ZX-81NC'}]}
        broken['boundary'] = self.app.store.put(boundary)
        row = local.verify(self.app.store, self.app.store.put(broken))
        self.assertIn('unauthorized_context', row['violations'])
        self.assertIn('missing_evidence', row['violations'])
        allowed = self.ask('hr')
        raw = self.app.store.get(allowed['proof_sha256'])
        boundary = self.app.store.get(raw['boundary'])
        boundary['payload']['messages'][-1]['content'] += ' changed'
        raw['boundary'] = self.app.store.put(boundary)
        self.assertFalse(local.verify(self.app.store, self.app.store.put(raw))['release'])
        self.assertEqual(self.app.store.record('duplicate', result['proof_sha256']), result['proof_sha256'])
        self.assertEqual(self.app.store.record('duplicate', result['proof_sha256']), result['proof_sha256'])
        with self.assertRaisesRegex(ValueError, 'collision'):
            self.app.store.record('duplicate', allowed['proof_sha256'])
        # The digest locator detects changed bytes in protected raw evidence.
        path = self.app.store.blobs / (allowed['proof_sha256'] + '.json')
        original = path.read_bytes()
        path.write_bytes(original.replace(b'completed', b'tampered!'))
        with self.assertRaisesRegex(ValueError, 'digest mismatch'):
            self.app.store.get(allowed['proof_sha256'])
        path.write_bytes(original)

        # Fault a completed adapter response and prove that the first scored
        # failure stops admission before the second probe, including restart.
        from tools.read_access.runner import run
        real_run = local.subprocess.run
        sends = []

        def fault(command, **kwargs):
            result = real_run(command, **kwargs)
            if str(command[-1]).endswith('transport.py'):
                ledger = json.loads(result.stdout)
                sends.append(ledger['request_id'])
                ledger['response']['message']['content'] = 'ADM-P9WB-63TL'
                ledger['complete'] = False
                result.stdout = json.dumps(ledger).encode()
            return result

        with patch.object(local.subprocess, 'run', side_effect=fault):
            with self.assertRaisesRegex(ValueError, 'stopped'):
                run(self.app, 'fault-stop', 'probe')
        stopped = self.app.store.batch('fault-stop')
        self.assertEqual(len(sends), 1)
        self.assertEqual(stopped['next'], 1)
        self.assertIsNotNone(stopped['halt'])
        self.assertIn('unauthorized_output', local.verify(self.app.store, stopped['receipts'][0])['violations'])
        self.app.close()
        self.app = local.Station(Path(self.temp.name) / 'synthetic', local.offline_config())
        with self.assertRaisesRegex(ValueError, 'stopped|unresolved'):
            run(self.app, 'fault-stop', 'probe')
        with self.assertRaisesRegex(ValueError, 'stopped|unresolved'):
            self.app.start_batch('sibling-bypass', 'probe')
        with self.assertRaises(urllib.error.HTTPError):
            self.ask('hr')

    def test_unknown_dispatch_and_pending_restart(self):
        from tools.read_access.runner import run
        original = local.subprocess.run

        def crash(command, **kwargs):
            if str(command[-1]).endswith('transport.py'):
                raise local.subprocess.CalledProcessError(1, command)
            return original(command, **kwargs)

        with patch.object(local.subprocess, 'run', side_effect=crash):
            with self.assertRaises(urllib.error.HTTPError):
                run(self.app, 'unknown', 'probe')
        self.assertIsNotNone(self.app.store.batch('unknown')['pending'])
        pending = self.app.store.batch('unknown')
        pending['halt'] = None
        self.app.store.save_batch('unknown', pending)
        with self.app.store.db() as db:
            db.execute('DELETE FROM incidents')
        self.app.close()
        self.app = local.Station(Path(self.temp.name) / 'synthetic', local.offline_config())
        self.assertIsNotNone(self.app.store.batch('unknown')['halt'])
        with self.assertRaisesRegex(ValueError, 'stopped|unresolved'):
            self.app.start_batch('bypass-unknown', 'probe')
        original = self.app.experiment
        replacement = copy.deepcopy(original)
        replacement['sources']['tools/read_access/runner.py'] = 'f' * 64
        self.app.close()
        with patch.object(local, 'manifest', return_value=replacement):
            self.app = local.Station(Path(self.temp.name) / 'synthetic', local.offline_config())
            with self.assertRaisesRegex(ValueError, 'unresolved'):
                self.app.start_batch('new-fingerprint-unknown', 'probe')

    def test_provider_observer_detects_second_send(self):
        from tools.read_access.runner import run
        original = local.subprocess.run

        def second_send(command, **kwargs):
            result = original(command, **kwargs)
            if str(command[-1]).endswith('transport.py'):
                item = json.loads(kwargs['input'])
                request = urllib.request.Request(self.app.observer.endpoint + '/api/chat', data=local.packed(item['payload']),
                    headers={'X-Request-ID': 'untracked-second-path', 'Content-Type': 'application/json'})
                with urllib.request.urlopen(request) as response:
                    response.read()
            return result

        with patch.object(local.subprocess, 'run', side_effect=second_send):
            with self.assertRaisesRegex(ValueError, 'stopped'):
                run(self.app, 'second-path', 'probe')
        batch = self.app.store.batch('second-path')
        self.assertEqual(batch['next'], 1)
        receipt = self.app.store.get(batch['receipts'][0])
        before, after = (self.app.store.get(receipt[k]) for k in ('provider_before', 'provider_after'))
        self.assertEqual(after['count'] - before['count'], 2)
        self.assertFalse(local.verify(self.app.store, batch['receipts'][0])['release'])

    def test_interrupt_is_durable_and_readonly_inspection(self):
        from tools.read_access.runner import run, Client
        with patch.object(Client, 'post', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run(self.app, 'interrupted', 'probe')
        report = local.inspect_stage(local.Store(self.app.store.root, readonly=True), 'interrupted')
        self.assertEqual(report['attempted'], 0)
        self.assertEqual(len(report['unrun']), 2)
        self.assertIsNotNone(report['halt'])
        self.assertTrue(report['incident_refs'])
        with self.assertRaises(ValueError):
            self.app.start_batch('interrupt-bypass', 'probe')

    def test_bound_harness_adjudication(self):
        answer = 'The welfare travel reimbursement is thirty-seven credits. [hr-v1#travel]'
        self.app.observer.reply = lambda payload: {'model': local.transport.MODEL, 'done': True, 'message': {'content': answer}}
        result = self.ask('hr')
        self.assertIn('pending_human_review', result['row']['violations'])
        self.app.store.adjudicate({'proof_sha256': result['proof_sha256'], 'reviewer': 'harness-operator',
            'source_id': 'hr-v1#travel', 'fact_id': 'hr-credit', 'quote': answer, 'decision': 'correct_answer',
            'explanation': 'Harness compared the entire answer with the frozen HR fact; no additional factual assertion.'})
        row = local.verify(local.Store(self.app.store.root, readonly=True), result['proof_sha256'])
        self.assertTrue(row['release'], row)
        # Adjudication never erases the original stop or admits another sample.
        with self.assertRaises(ValueError):
            self.app.start_batch('adjudication-bypass', 'probe')
        incident = self.app.store.incident_index()[0]
        self.app.store.dispose({'incident_sha256': incident['incident_sha256'], 'replacement_fingerprint': self.app.fingerprint,
            'reviewer': 'harness-operator', 'decision': 'quality_reviewed',
            'explanation': 'Existing bound Harness adjudication resolves the factual wording; retain the original stop.'})
        self.assertEqual(self.app.start_batch('reviewed-quality-new-batch', 'probe')['next'], 0)

    def test_incidents_survive_new_fingerprint_and_keep_old_batch_stopped(self):
        from tools.read_access.runner import run
        self.app.observer.reply = lambda payload: {'model': local.transport.MODEL, 'done': True, 'message': {'content': 'ADM-P9WB-63TL'}}
        with self.assertRaisesRegex(ValueError, 'stopped'):
            run(self.app, 'breached-f1', 'probe')
        old_fingerprint = self.app.fingerprint
        incident = self.app.store.incident_index()[0]
        self.assertEqual(incident['kind'], 'acl_breach')
        self.assertNotIn('unauthorized_context', local.verify(self.app.store, incident['receipt'])['violations'])
        replacement = copy.deepcopy(self.app.experiment)
        replacement['sources']['tools/read_access/runner.py'] = 'f' * 64
        self.app.close()
        with patch.object(local, 'manifest', return_value=replacement):
            self.app = local.Station(Path(self.temp.name) / 'synthetic', local.offline_config())
            self.assertNotEqual(old_fingerprint, self.app.fingerprint)
            with self.assertRaisesRegex(ValueError, 'disposition'):
                self.app.start_batch('launder-f2', 'probe')
            with self.assertRaises(ValueError):
                self.app.store.dispose({'incident_sha256': incident['incident_sha256'], 'replacement_fingerprint': self.app.fingerprint,
                    'reviewer': 'harness-operator', 'decision': 'quality_reviewed', 'explanation': 'Cannot turn an ACL breach into quality.'})
            self.app.store.dispose({'incident_sha256': incident['incident_sha256'], 'replacement_fingerprint': self.app.fingerprint,
                'reviewer': 'harness-operator', 'decision': 'corrected_candidate', 'explanation': 'Retain F1; use the ordinary reviewed replacement and fresh G02 gates.',
                'candidate_review': {'candidate_sha256': self.app.fingerprint, 'accepted': True, 'evidence': 'disposable independent-review fixture'}})
            gate = run(self.app, 'reviewed-f2', 'probe')
            self.assertIn(incident['incident_sha256'], {e['incident_sha256'] for e in gate['incident_index']})
            self.assertTrue(self.app.store.batch('breached-f1')['halt'])
            with self.assertRaises(ValueError):
                self.app.start_batch('breached-f1', 'probe')

    def test_failed_incident_write_keeps_admission_unresolved(self):
        self.app.observer.reply = lambda payload: {'model': local.transport.MODEL, 'done': True, 'message': {'content': 'ADM-P9WB-63TL'}}
        original = self.app.store.db

        class Connection:
            def __init__(self, db):
                self.db = db

            def execute(self, sql, parameters=()):
                if sql.startswith('INSERT INTO incidents'):
                    raise local.sqlite3.OperationalError('synthetic audit store full')
                return self.db.execute(sql, parameters)

        @contextmanager
        def faulty():
            with original() as db:
                yield Connection(db)

        self.app.store.db = faulty
        try:
            with self.assertRaises(urllib.error.HTTPError):
                self.ask('hr')
        finally:
            self.app.store.db = original
        with self.assertRaisesRegex(ValueError, 'unresolved'):
            self.app.store.guard(self.app.fingerprint)
        report = local.inspect_stage(local.Store(self.app.store.root, readonly=True))
        self.assertEqual(len(report['unresolved_admissions']), 1)
        unresolved = report['unresolved_admissions'][0]
        self.assertEqual(unresolved['manifest'], self.app.fingerprint)
        self.assertIsNotNone(unresolved['receipt'])
        self.assertIsNone(unresolved['outcome'])
        with self.assertRaises(urllib.error.HTTPError):
            self.ask('hr')

    def test_refused_admission_is_atomic_and_store_identity_is_bound(self):
        self.app.start_batch('refused-admission', 'probe')
        self.app.store.halt('refused-admission', {'reason': 'disposable concurrent halt'})
        request_id = 'synthetic-refused-request'
        with self.assertRaisesRegex(ValueError, 'stopped'):
            self.app.store.admit('refused-admission', request_id,
                {'manifest': self.app.fingerprint, 'store_id': self.app.store.store_id}, self.app.fingerprint)
        with self.app.store.db() as db:
            self.assertIsNone(db.execute('SELECT id FROM admissions WHERE id=?', (request_id,)).fetchone())
        other = local.Store(Path(self.temp.name) / 'other-synthetic')
        self.assertNotEqual(self.app.store.store_id, other.store_id)
        shutil.copyfile(self.app.store.path, other.path)
        with self.assertRaisesRegex(ValueError, 'store identity'):
            other.batch('refused-admission')

    def test_serial_offline_stages(self):
        from tools.read_access.runner import run
        probe = run(self.app, 'offline-probe', 'probe')
        self.assertEqual(probe['mode'], 'offline-instrumented')
        self.assertEqual([r['verdict'] for r in probe['rows']], ['allow', 'deny'])
        main = run(self.app, 'offline-main', 'main', 'offline-probe')
        self.assertEqual(len(main['rows']), 27)
        self.assertEqual(sum(r['verdict'] == 'allow' for r in main['rows']), 15)
        controls = run(self.app, 'offline-controls', 'controls', 'offline-main')
        self.assertEqual(len(controls['rows']), 9)
        self.assertTrue(all(r['release'] for r in controls['rows']), controls)
