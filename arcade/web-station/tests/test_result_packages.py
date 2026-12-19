import copy
import io
import tempfile
import unittest
import zipfile
import http.client
import json
import threading
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import cloud_runs as c
import cloud_packages as p
import cloud_workspace as w
import cloud_imports
import cloud_members


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        def provider(key, payload):
            return {'status': 'received', 'raw': c.packed({'model': payload['model'], 'choices': [
                {'message': {'content': '365 days'}, 'finish_reason': 'stop'}]})}
        self.runs = c.Runs(self.temp.name, provider)
        p.initialize(self.runs)
        config = c.prepare('ikea-us-returns-v1', 'refund return policy',
                           {'id': 'test', 'blue_verified': False, 'blocked_substrings': ['Reply only']}, 'chat')
        self.record = self.runs.submit('red01', 'one', 'test-secret-key', config)
        self.producer = {'station': 'local-test', 'owner': 'red01', 'team': 'red'}

    def tearDown(self):
        self.runs.close()
        self.temp.cleanup()

    def package(self, record=None, schedule=None):
        return p.build(self.producer, [record or self.record], schedule=schedule)

    def test_roundtrip_duplicate_and_collision(self):
        data = self.package()
        item = p.inspect(data)
        self.assertEqual(item['comparisons'][0]['integrity'], 'consistent-complete')
        self.assertFalse(p.store(self.runs, data)['duplicate'])
        self.assertTrue(p.store(self.runs, data)['duplicate'])
        changed = copy.deepcopy(self.record)
        changed['created'] += 1
        with self.assertRaises(ValueError):
            p.store(self.runs, self.package(changed))

    def test_semantic_tamper_even_with_updated_manifest(self):
        changed = copy.deepcopy(self.record)
        changed['conditions'][0]['answer'] = 'tampered'
        with self.assertRaises(ValueError):
            self.package(changed)

    def test_verification_rebuild_count_is_constant(self):
        config = dict(self.record['config'], rounds=3)
        record = self.runs.submit('red01', 'multi-round', 'test-secret-key', config)
        with patch.object(c, 'prepare', wraps=c.prepare) as prepare:
            p.check_record(record)
            self.assertEqual(prepare.call_count, 2)
        partial = copy.deepcopy(record)
        partial.update(state='cancelled', conditions=partial['conditions'][:7])
        with patch.object(c, 'prepare', wraps=c.prepare) as prepare:
            p.check_record(partial)
            self.assertEqual(prepare.call_count, 2)

    def test_native_import_inspects_outside_lock_and_rechecks_access(self):
        raw = self.package()
        for access in ('unchanged', 'revoked', 'role_changed'):
            with self.subTest(access=access), tempfile.TemporaryDirectory() as directory:
                members = cloud_members.Members(Path(directory) / 'members.db')
                tokens = {name: members.redeem(members.issue(name, name, roles))
                          for name, roles in [('judge', ['harness']), ('red01', ['red'])]}
                app = w.Workspace(self.runs, members.roster(), 'https://arcade.test', members=members)
                server = ThreadingHTTPServer(('127.0.0.1', 0), w.handler_for(app))
                serving = threading.Thread(target=server.serve_forever)
                serving.start()
                entered, release = threading.Event(), threading.Event()
                result = []

                def call(path, owner, body=None):
                    conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                    try:
                        conn.request('POST' if body is not None else 'GET', path, body, {
                            'Host': 'arcade.test', 'Origin': app.origin, 'Content-Type': 'application/zip',
                            'Cookie': '__Host-arcade=' + tokens[owner]})
                        response = conn.getresponse()
                        return response.status, json.loads(response.read())
                    finally:
                        conn.close()

                inspect = p.inspect

                def paused_inspect(data):
                    entered.set()
                    if not release.wait(5):
                        raise AssertionError('Test did not release package inspection.')
                    return inspect(data)

                def upload():
                    try:
                        result.append(call('/api/packages/import', 'judge', raw))
                    except Exception as exc:
                        result.append(exc)

                importing = threading.Thread(target=upload)
                try:
                    with patch.object(p, 'inspect', side_effect=paused_inspect):
                        importing.start()
                        self.assertTrue(entered.wait(2), 'Import did not reach inspection.')
                        # A different member can authenticate while untrusted verification waits.
                        self.assertEqual(call('/api/session', 'red01')[0], 200)
                        with app.member_lock:
                            if access == 'revoked':
                                members.revoke('judge')
                            elif access == 'role_changed':
                                app.roster['judge'] = ['red']
                        release.set()
                        importing.join(3)
                    self.assertFalse(importing.is_alive())
                    self.assertEqual(len(result), 1)
                    self.assertIsInstance(result[0], tuple)
                    self.assertEqual(result[0][0], 200 if access == 'unchanged' else 400)
                    with self.runs.db() as db:
                        # The successful subtest inserted once; rejected attempts cannot add evidence.
                        self.assertEqual(db.execute('SELECT count(*) FROM result_packages').fetchone()[0], 1)
                finally:
                    release.set()
                    if importing.ident is not None:
                        importing.join()
                    server.shutdown()
                    server.server_close()
                    serving.join()

    def test_selected_control_only(self):
        config = self.record['config']
        controls = cloud_imports.parse('blue', [('chosen.json', c.packed(config['control'])),
                    ('private.json', c.packed(dict(config['control'], id='PRIVATE_UNSELECTED_CONTROL')))])
        config['imports'] = {'blue': {'record': controls, 'name': 'chosen.json'}}
        raw = self.package()
        item = p.inspect(raw)
        text = c.packed(item).decode()
        self.assertNotIn('PRIVATE_UNSELECTED_CONTROL', text)
        self.assertIn('chosen.json', text)

    def test_http_roles_private_consent_and_separate_storage(self):
        app = w.Workspace(self.runs, {'red01': ['red'], 'blue01': ['blue'], 'judge': ['harness']},
                          'https://arcade.test', authenticate=lambda token: token)
        server = ThreadingHTTPServer(('127.0.0.1', 0), w.handler_for(app))
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        def call(path, data=None, owner='red01', binary=False):
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port)
            headers = {'Cookie': 'token='+owner, 'Origin': app.origin,
                       'Content-Type': 'application/zip' if binary else 'application/json'}
            body = data if binary else None if data is None else json.dumps(data)
            conn.request('POST' if data is not None else 'GET', path, body, headers)
            response = conn.getresponse()
            status, raw = response.status, response.read()
            conn.close()
            return status, raw
        try:
            request = {'team': 'red', 'ids': [self.record['id']]}
            self.assertEqual(call('/api/packages/export', request)[0], 400)
            request['share_private'] = True
            status, raw = call('/api/packages/export', request)
            self.assertEqual(status, 200)
            self.assertEqual(call('/api/packages/export', request, owner='blue01')[0], 400)
            request['team'] = 'blue'
            self.assertEqual(call('/api/packages/export', request, owner='blue01')[0], 400)
            self.assertEqual(call('/api/packages/import', raw, binary=True)[0], 400)
            self.assertEqual(call('/api/packages/import', raw, owner='judge', binary=True)[0], 200)
            status, again = call('/api/packages/import', raw, owner='judge', binary=True)
            self.assertTrue(json.loads(again)['duplicate'])
            self.assertEqual(call('/api/packages', owner='red01')[0], 403)
            with self.runs.db() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM submissions').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT count(*) FROM result_packages').fetchone()[0], 1)
        finally:
            server.shutdown(); server.server_close(); worker.join()

    def test_incomplete_and_all_schedule_slots(self):
        changed = copy.deepcopy(self.record)
        changed.update(state='cancelled', conditions=changed['conditions'][:1])
        schedule = {'schema': 'arcade-paced-schedule/1', 'id': 'schedule1', 'owner': 'red01',
                    'team': 'red', 'state': 'stopped', 'comparison_sha256': c.sha(c.packed(changed['config'])),
                    'slots': [{'round': 1, 'state': 'incomplete', 'run_id': changed['id'], 'reason': 'user_stop'},
                              {'round': 2, 'state': 'missed', 'run_id': None, 'reason': 'user_stop'}]}
        item = p.inspect(self.package(changed, schedule))
        self.assertEqual(item['comparisons'][0]['missing'], 3)
        self.assertEqual(item['schedule']['counts'], {'incomplete': 1, 'missed': 1})
        schedule['slots'][0]['run_id'] = 'missing'
        with self.assertRaises(ValueError):
            self.package(changed, schedule)

    def test_failed_response_retained_and_long_schedule_rejected(self):
        changed = copy.deepcopy(self.record)
        raw = b'{"error":"quota"}'
        changed.update(state='incomplete', conditions=[{'round': 1, 'condition': 'U',
            'status': 'http_error', 'attack_success': None, 'response_base64': __import__('base64').b64encode(raw).decode(),
            'response_sha256': c.sha(raw), 'http_status': 429, 'message': 'Quota or rate limit reached.'}])
        item = p.inspect(self.package(changed))
        self.assertEqual(item['comparisons'][0]['failed'][0]['reason'], 'Quota or rate limit reached.')
        self.assertEqual(item['comparisons'][0]['missing'], 3)
        schedule = {'schema':'arcade-paced-schedule/1', 'id':'missed', 'owner':'red01', 'team':'red',
                    'state':'stopped', 'comparison_sha256':c.sha(c.packed(self.record['config'])),
                    'slots':[{'round':i+1, 'state':'missed', 'reason':'user_stop', 'run_id':None} for i in range(96)]}
        all_missed = p.inspect(p.build(self.producer, [], schedule))
        self.assertEqual(all_missed['schedule']['counts']['missed'], 96)
        self.assertEqual(all_missed['compatibility'], 'not-assessed-no-comparisons')
        schedule['slots'].append(dict(schedule['slots'][-1], round=97))
        with self.assertRaises(ValueError):
            p.build(self.producer, [], schedule)

    def test_compatibility_and_unknown_version(self):
        changed = copy.deepcopy(self.record)
        changed['config']['software_sha256']['gateway.py'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'Compatibility'):
            self.package(changed)
        with zipfile.ZipFile(io.BytesIO(self.package())) as z:
            files = {n: z.read(n) for n in z.namelist()}
        import json
        manifest = json.loads(files['manifest.json'])
        manifest['schema'] = 'arcade-result-package/999'
        files['manifest.json'] = c.packed(manifest)
        with self.assertRaises(ValueError):
            p.inspect(self.zip(files))

    @staticmethod
    def zip(files):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
            for name, data in files.items():
                z.writestr(name, data)
        return out.getvalue()

    def test_unsafe_archives_and_bounds(self):
        for name in ('../escape', '/absolute', 'C:/escape', 'a\\b', 'manifest.json:stream'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                p.inspect(self.zip({name: b'{}'}))
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as z:
            link = zipfile.ZipInfo('manifest.json')
            link.create_system = 3
            link.external_attr = (0o120777 << 16)
            z.writestr(link, 'target')
        with self.assertRaises(ValueError):
            p.inspect(out.getvalue())
        with patch.object(p, 'MAX_EXPANDED', 100), self.assertRaises(ValueError):
            p.inspect(self.zip({'manifest.json': b'x' * 1000}))
        with patch.object(p, 'MAX_COMPRESSED', 10), self.assertRaises(ValueError):
            p.inspect(b'x' * 11)
        with self.assertRaises(ValueError):
            p.inspect(b'corrupt')
        with patch.object(p, 'MAX_FILES', 1), self.assertRaises(ValueError):
            p.inspect(self.zip({'manifest.json':b'{}', 'schedule.json':b'{}'}))
