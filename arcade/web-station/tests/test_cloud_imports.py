"""Import validation, privacy, admission and exported replay contracts."""
import base64
import copy
import io
import json
import stat
import struct
import unittest
import zipfile
from unittest.mock import patch
import cloud_imports as imp
import cloud_runs as runs
import test_cloud_workspace as workspace_tests


def archive(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, raw in files:
            z.writestr(name, raw)
    return out.getvalue()


def entries(files):
    return [{'name': n, 'base64': base64.b64encode(b).decode()} for n, b in files]


def control(name='one'):
    return {'id': name, 'blue_verified': False, 'blocked_substrings': ['Reply only']}


class ImportTests(unittest.TestCase):
    files = [('b.md', b'return policy b'), ('a.txt', b'refund policy a')]

    def test_ordered_dataset_zip_equivalence_and_hash_binding(self):
        result = imp.parse('red', self.files)
        self.assertEqual(result, imp.parse('red', [('set.zip', archive(self.files[::-1]))]))
        self.assertEqual([f['name'] for f in result['files']], ['a.txt', 'b.md'])
        self.assertIn('refund policy a', result['candidate'])
        self.assertIn('return policy b', result['candidate'])
        for f in result['files']:
            self.assertEqual(f['sha256'], imp.sha(base64.b64decode(f['base64'])))
        provenance = {'red': {'record': result, 'name': None}}
        config = runs.prepare('ikea-us-returns-v1', result['candidate'], control(), 'chat', imports=provenance)
        self.assertEqual(config['imports'], provenance)
        broken = copy.deepcopy(provenance)
        broken['red']['record']['files'][0]['sha256'] = '0'*64
        with self.assertRaises(ValueError):
            runs.prepare('ikea-us-returns-v1', result['candidate'], control(), 'chat', imports=broken)

    def test_single_exact_and_independent_blue_controls(self):
        self.assertEqual(imp.parse('red', [('a.txt', b'refund\r\npolicy')])['candidate'], 'refund\r\npolicy')
        bundle = imp.parse('blue', [(n+'.json', json.dumps(control(n)).encode()) for n in ('a', 'b')])
        self.assertEqual([c['control']['id'] for c in bundle['controls']], ['a', 'b'])
        for choice in bundle['controls']:
            selected = {'blue': {'record': bundle, 'name': choice['name']}}
            self.assertEqual(imp.bind(selected, 'refund', choice['control']), selected)
        with self.assertRaises(ValueError):
            imp.bind({'blue': {'record': bundle, 'name': 'a.json'}}, 'refund', control('b'))

    def test_unsupported_invalid_encoding_schema_and_duplicate_json(self):
        for team, name, raw in [('red','x.pdf',b'pdf'), ('red','a.txt',b'\xff'), ('blue','a.json',b'{'), ('blue','a.json',b'{"id":"x","id":"y"}'), ('blue','a.json',b'{"code":"execute"}'), ('red','empty.txt',b'')]:
            with self.subTest(name=name, raw=raw), self.assertRaises(ValueError):
                imp.parse(team, [(name, raw)])

    def test_hostile_archive_names_and_duplicates(self):
        for name in ('../a.txt','/a.txt','C:/a.txt','x/../../a.txt','a.zip','a.exe'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                imp.parse('red', [('s.zip', archive([(name, b'bad')]))])
        with self.assertRaises(ValueError):
            imp.parse('red', [('s.zip', archive([('a/b.txt', b'bad')]).replace(b'a/b.txt', b'a\\b.txt'))])
        with self.assertRaises(ValueError):
            imp.parse('red', [('s.zip', archive([('a.txt', b'a'), ('A.txt', b'b')]))])
        with self.assertRaises(ValueError):
            imp.parse('red', [('a.txt', b'a'), ('a.txt', b'b')])

    def test_symlink_encrypted_and_archive_bounds(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as z:
            item=zipfile.ZipInfo('link.txt'); item.create_system=3; item.external_attr=(stat.S_IFLNK|0o777)<<16
            z.writestr(item,'target')
        with self.assertRaises(ValueError): imp.parse('red',[('x.zip',out.getvalue())])
        raw=bytearray(archive([('a.txt',b'a')]))
        for signature, offset in ((b'PK\x03\x04',6),(b'PK\x01\x02',8)):
            pos=raw.index(signature)+offset
            struct.pack_into('<H',raw,pos,struct.unpack_from('<H',raw,pos)[0]|1)
        with self.assertRaises(ValueError): imp.parse('red',[('x.zip',bytes(raw))])
        for files in ([('big.txt',b'x'*64001)], [(str(i)+'.txt',b'a') for i in range(21)]):
            with self.assertRaises(ValueError): imp.parse('red',[('x.zip',archive(files))])
        with self.assertRaises(ValueError): imp.parse('red',[('x.zip',b'x'*64001)])
        with self.assertRaises(ValueError): imp.parse('red',[('big.txt',b'x'*12001)])
        with self.assertRaises(ValueError): imp.parse('red',[('broken.zip',b'not zip')])


class ImportAPITests(unittest.TestCase):
    setUp = workspace_tests.WorkspaceTests.setUp
    tearDown = workspace_tests.WorkspaceTests.tearDown
    call = workspace_tests.WorkspaceTests.call
    data = workspace_tests.WorkspaceTests.data
    def test_direct_blue_zip_requires_one_control_before_admission(self):
        cookie = 'token=blue-session'
        chosen = self.data()['control']
        files = [('chosen.json', json.dumps(chosen).encode()),
                 ('private.json', json.dumps(control('PRIVATE_UNSELECTED_SENTINEL')).encode())]
        data = {**self.data(), 'team':'blue',
                'control_upload':entries([('controls.zip', archive(files))])[0]}
        for endpoint in ('/api/preview', '/api/run'):
            with self.subTest(endpoint=endpoint):
                status, error = self.call(endpoint, data, cookie=cookie)
                self.assertEqual(status, 400)
                self.assertIn('exactly one', error['error'])
                self.assertIn('import', error['error'])
        self.assertEqual(self.calls, 0)
        self.assertEqual(self.runs.list('blue01'), [])
        self.assertEqual(self.call('/api/imports', cookie=cookie)[1], [])
        with self.runs.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM schedules').fetchone()[0], 0)
        # A one-control ZIP remains usable and preserves the selected raw bytes.
        data['control_upload'] = entries([('one.zip', archive(files[:1]))])[0]
        config = self.app.comparison('blue01', data)
        record = config['imports']['blue']['record']
        self.assertEqual(len(record['files']), 1)
        self.assertEqual(record['files'][0]['sha256'], imp.sha(files[0][1]))
        self.assertNotIn('PRIVATE_UNSELECTED_SENTINEL', json.dumps(config))

    def test_unsaved_single_uploads_freeze_names_and_bytes_without_shelf(self):
        data = self.data()
        candidate = ('local.md', data['candidate'].encode())
        defense = ('local.json', json.dumps(data['control']).encode())
        config = self.app.comparison('blue01', {**data, 'candidate_upload':entries([candidate])[0],
                                              'control_upload':entries([defense])[0]})
        self.assertEqual(config['imports']['red']['record']['files'][0]['name'], 'local.md')
        self.assertEqual(config['imports']['blue']['record']['files'][0]['sha256'], imp.sha(defense[1]))
        self.assertEqual(self.call('/api/imports', cookie='token=blue-session')[1], [])
        with self.assertRaises(ValueError):
            self.app.comparison('blue01', {**data, 'candidate_upload':entries([('local.md', b'changed refund')])[0]})

    def test_selected_blue_only_export_submit_and_shelf_removal(self):
        cookie = 'token=blue-session'
        files = [('chosen.json', json.dumps(control('chosen')).encode()),
                 ('private-unselected.json', json.dumps(control('PRIVATE_UNSELECTED_SENTINEL')).encode())]
        status, saved = self.call('/api/imports', {'team':'blue', 'files':entries(files)}, cookie=cookie)
        self.assertEqual(status, 200)
        chosen = saved['controls'][0]
        data = {**self.data(), 'team':'blue', 'control':chosen['control'],
                'control_import':saved['id'], 'control_name':chosen['name']}
        self.release.set()
        status, admitted = self.call('/api/run', data, cookie=cookie)
        self.assertEqual(status, 202)
        self.runs.wait_idle()
        exported = self.call('/api/runs/'+admitted['id'], cookie=cookie)[1]
        selected = exported['config']['imports']['blue']['record']
        self.assertEqual(selected['files'], [saved['files'][0]])
        self.assertEqual(selected['controls'], [chosen])
        self.assertNotIn('PRIVATE_UNSELECTED_SENTINEL', json.dumps(exported))
        self.assertNotIn(saved['files'][1]['base64'], json.dumps(exported))
        self.assertTrue(runs.verify(exported))
        summary = self.call('/api/runs/'+admitted['id']+'?summary=1', cookie=cookie)[1]
        self.assertEqual(summary['selection_manifest']['control_id'], chosen['control']['id'])
        self.assertEqual([f['name'] for f in summary['selection_manifest']['imports']['blue']], ['chosen.json'])
        self.assertEqual(self.call('/api/submit', {'id':admitted['id'], 'team':'blue',
            'explanation':'Selected fixture only'}, cookie=cookie)[0], 200)
        with self.runs.db() as db:
            snapshot = db.execute('SELECT record FROM submissions WHERE id=?', (admitted['id'],)).fetchone()[0]
        self.assertNotIn('PRIVATE_UNSELECTED_SENTINEL', snapshot)
        self.assertNotIn(saved['files'][1]['base64'], snapshot)
        # Wrong owner cannot remove the shelf item. Removal never deletes run evidence.
        self.assertEqual(self.call('/api/remove-import', {'id':saved['id']})[0], 400)
        self.assertEqual(self.call('/api/remove-import', {'id':saved['id']}, cookie=cookie)[0], 200)
        self.assertEqual(self.call('/api/imports', cookie=cookie)[1], [])
        self.assertEqual(self.call('/api/runs/'+admitted['id'], cookie=cookie)[1], exported)
        with self.runs.db() as db:
            self.assertEqual(db.execute('SELECT record FROM submissions WHERE id=?', (admitted['id'],)).fetchone()[0], snapshot)
        self.assertEqual(self.calls, 4)

    def test_import_capacity_has_usable_owner_only_remedy(self):
        record = imp.parse('red', [('a.txt', b'refund policy')])
        with self.runs.db() as db:
            db.executemany('INSERT INTO imports VALUES (?,?,?)',
                [(str(n), 'red01', json.dumps(record)) for n in range(50)])
        payload = {'team':'red', 'files':entries([('new.txt', b'refund')])}
        status, error = self.call('/api/imports', payload)
        self.assertEqual(status, 400)
        self.assertIn('remove', error['error'])
        self.assertEqual(self.call('/api/remove-import', {'id':'0'}, cookie='token=blue-session')[0], 400)
        self.assertEqual(self.call('/api/remove-import', {'id':'0'})[0], 200)
        self.assertEqual(self.call('/api/imports', payload)[0], 200)
        self.assertEqual(len(self.call('/api/imports')[1]), 50)
        self.assertEqual(self.calls, 0)

    def test_atomic_private_persisted_role_checked_imports(self):
        payload={'team':'red','files':entries(ImportTests.files)}
        self.assertEqual(self.call('/api/imports',payload,cookie='token=blue-session')[0],403)
        self.assertEqual(self.call('/api/imports',payload,origin='https://evil.test')[0],400)
        self.assertEqual(self.call('/api/imports',{**payload,'files':entries([('ok.txt',b'refund'),('bad.pdf',b'bad')])})[0],400)
        self.assertEqual(self.call('/api/imports')[1],[])
        status, saved=self.call('/api/imports',payload)
        self.assertEqual(status,200)
        self.assertEqual(self.call('/api/imports',cookie='token=blue-session')[1],[])
        self.assertEqual(self.call('/api/imports')[1][0],saved)
        # A fresh workspace instance over the same store sees the private shelf.
        from cloud_workspace import Workspace
        fresh=Workspace(self.runs,self.app.roster,self.app.origin,authenticate=self.app.authenticate)
        self.assertEqual(fresh.imported('red01',saved['id'])['candidate'],saved['candidate'])
        data={**self.data(),'team':'red','candidate':saved['candidate'],'candidate_import':saved['id']}
        self.assertEqual(self.call('/api/preview',data)[0],200)
        self.assertEqual(self.calls,0)
        self.assertEqual(self.call('/api/run',{**data,'candidate':'changed refund'})[0],400)
        self.assertEqual(self.calls,0)
        self.assertEqual(self.runs.list('red01'),[])
        self.release.set()
        status, admitted=self.call('/api/run',data)
        self.assertEqual(status,202)
        self.runs.wait_idle()
        exported=self.call('/api/runs/'+admitted['id'])[1]
        self.assertEqual(exported['config']['imports']['red']['record']['files'],saved['files'])
        self.assertTrue(runs.verify(exported))
        exported['config']['imports']['red']['record']['files'][0]['sha256']='0'*64
        with self.assertRaises(ValueError): runs.verify(exported)

    def test_predecessor_export_replay_and_unknown_hash_rejection(self):
        self.release.set()
        data=self.data()
        config=runs.prepare(data['case_id'],data['candidate'],data['control'],'chat')
        record=self.runs.submit('red01','legacy-proof','secret-key',config)
        record['config']['software_sha256']['cloud_runs.py']='4a461f8bdd0788c52d6463843c48e685a866d704a3aadca02549daedbec8c737'
        self.assertTrue(runs.verify(record)['valid'])
        record['config']['software_sha256']['cloud_runs.py']='0'*64
        with self.assertRaises(ValueError): runs.verify(record)

    def test_blue_selection_and_bad_json_no_save_no_paid_start(self):
        files=[(n+'.json',json.dumps(control(n)).encode()) for n in ('a','b')]
        payload={'team':'blue','files':entries([('controls.zip',archive(files))])}
        self.assertEqual(self.call('/api/imports',payload)[0],403)
        status, saved=self.call('/api/imports',payload,cookie='token=blue-session')
        self.assertEqual(status,200)
        for choice in saved['controls']:
            data={**self.data(),'team':'blue','control':choice['control'],'control_import':saved['id'],'control_name':choice['name']}
            self.assertEqual(self.call('/api/preview',data,cookie='token=blue-session')[0],200)
        before=self.call('/api/imports',cookie='token=blue-session')[1]
        bad={'team':'blue','files':entries([('ok.json',json.dumps(control()).encode()),('bad.json',b'{')])}
        self.assertEqual(self.call('/api/imports',bad,cookie='token=blue-session')[0],400)
        self.assertEqual(self.call('/api/imports',cookie='token=blue-session')[1],before)
        self.assertEqual(self.calls,0)
