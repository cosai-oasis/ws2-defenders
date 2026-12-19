"""Exercise the packaged worker on localhost with disposable benign evidence."""
import base64
import hashlib
from http.client import HTTPSConnection
import json
from pathlib import Path
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from cloud_members import Members
from evidence_station import PILOT_WORKER_REVISION, canonical


def main():
    if len(sys.argv) > 1:
        from PyInstaller.archive.readers import CArchiveReader

        archive = CArchiveReader(sys.argv[1])
        pyz, = (name for name in archive.toc if name.endswith('.pyz'))
        modules = set(archive.open_embedded_archive(pyz).toc) | set(archive.toc)
        assert {'evidence_station', 'cloud_members', 'mac_pilot_tls'} <= modules
        assert not modules & {'cloud_runs', 'cloud_workspace', 'local_pilot', 'cloud_chat',
                              'duke_client', 'gateway', 'experiment', 'keyword_preview'}
    with TemporaryDirectory() as folder:
        root = Path(folder)
        cert, key = root / 'localhost.pem', root / 'localhost-key.pem'
        config = root / 'tls.cnf'
        config.write_text('[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=ext\n'
                          '[dn]\nCN=localhost\n[ext]\nsubjectAltName=DNS:localhost\n')
        openssl = shutil.which('openssl') or r'C:\Program Files\Git\usr\bin\openssl.exe'
        subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-config', str(config),
                        '-out', str(cert), '-keyout', str(key)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        members = Members(root / 'members.sqlite3')
        invites = {role: members.issue(role, role.title() + ' local pilot', [role])
                   for role in ('red', 'blue', 'harness')}
        raw = canonical({'model': 'fixture-chat', 'choices': [{'finish_reason': 'stop',
                         'message': {'content': 'Synthetic response'}}]})
        rows = [{'round': 1, 'condition': c, 'status': 'received', 'finish_reason': 'stop',
                 'answer': 'Synthetic response', 'returned_model': 'fixture-chat', 'model_mismatch': False,
                 'response_base64': base64.b64encode(raw).decode(),
                 'response_sha256': hashlib.sha256(raw).hexdigest()} for c in 'UWMB']
        record = {'schema': 'arcade-duke-keyword/1', 'state': 'provisional', 'owner': 'red',
                  'config': {'model': 'fixture-chat', 'rounds': 1, 'case': {'id': 'fixture'}, 'temperature': 0.0},
                  'conditions': rows}
        record['config']['conditions'] = [{
            'condition': 'B', 'retrieved': [{'source': 'private source'}], 'sources': [],
            'request': {'model': 'fixture-chat', 'system': [{'type': 'text', 'text': 'private text'}],
                        'messages': [{'role': 'user', 'content': 'How many days do I have to request a refund?'}]},
            'control_action': {'removed_serialized_source_hashes': ['private hash']},
        }]
        envelope = {'schema': 'arcade-harness-submission/2', 'submitter': 'red', 'record': record,
                    'snapshot_sha256': hashlib.sha256(canonical(record)).hexdigest()}
        store = root / 'runs'
        store.mkdir()
        evidence = store / 'runs.sqlite3'
        with sqlite3.connect(evidence) as db:
            db.execute('CREATE TABLE submissions(id TEXT PRIMARY KEY, owner TEXT NOT NULL, record TEXT NOT NULL)')
            db.execute('INSERT INTO submissions VALUES (?,?,?)', ('fixture', 'red', canonical(envelope)))
            db.execute('INSERT INTO submissions VALUES (?,?,?)', ('owner-mismatch', 'blue', canonical(envelope)))
            invalid = dict(record, config=dict(record['config'], case={'id': None}))
            db.execute('INSERT INTO submissions VALUES (?,?,?)', ('invalid-case', 'red', canonical(invalid)))
        db.close()
        before = evidence.read_bytes()
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        origin = f'https://localhost:{port}'
        command = sys.argv[1:] or [sys.executable, str(Path(__file__).with_name('local_launcher.py'))]
        ctx = ssl.create_default_context(cafile=str(cert))

        def request(path, data=None, cookie='', request_origin=origin):
            conn = HTTPSConnection('localhost', port, timeout=5, context=ctx)
            conn._create_connection = lambda address, timeout, source: socket.create_connection(
                ('127.0.0.1', address[1]), timeout, source)
            try:
                conn.request('POST' if data is not None else 'GET', path, body=data,
                             headers={'Origin': request_origin, 'Cookie': cookie, 'Content-Type': 'application/json'})
                reply = conn.getresponse()
                return reply.status, reply.headers, reply.read()
            finally:
                conn.close()

        worker = subprocess.Popen([*command, '--worker', '--members', members.path, '--store', str(store),
                                   '--origin', origin, '--port', str(port), '--tls-cert', str(cert), '--tls-key', str(key)])
        try:
            for _ in range(80):
                try:
                    status, headers, body = request('/')
                    break
                except (ConnectionRefusedError, TimeoutError):
                    if worker.poll() is not None:
                        raise RuntimeError('Worker exited. ' + (root / 'launcher.log').read_text())
                    time.sleep(.25)
            else:
                raise RuntimeError('Worker did not start.')
            assert status == 200 and headers['X-Arcade-Pilot-Revision'] == PILOT_WORKER_REVISION
            assert b'Evidence Review' in body
            for path in ('/app.js', '/style.css'):
                assert request(path)[0] == 200
            assert request('/api/session')[0] == 403
            for role, token in invites.items():
                data = canonical({'token': token})
                assert request('/api/activate', data, request_origin='https://invalid.test')[0] == 400
                status, headers, body = request('/api/activate', data)
                assert status == 200 and json.loads(body)['roles'] == [role]
                assert 'Secure; HttpOnly; SameSite=Strict' in headers['Set-Cookie']
                cookie = headers['Set-Cookie'].split(';')[0]
                assert request('/api/activate', data)[0] == 400
                assert json.loads(request('/api/session', cookie=cookie)[2])['roles'] == [role]
                submissions = json.loads(request('/api/submissions', cookie=cookie)[2])['submissions']
                expected = {'red': {'fixture', 'invalid-case'}, 'blue': {'owner-mismatch'},
                            'harness': {'fixture', 'owner-mismatch', 'invalid-case'}}[role]
                assert {row['id'] for row in submissions} == expected
                for row in submissions:
                    if row['id'] == 'fixture':
                        assert row['checked']['snapshot'] == 'Submission digest matches'
                    else:
                        assert row['checked'] is None
                assert request('/api/verify', canonical(envelope), cookie)[0] == (200 if role == 'harness' else 400)
                status, _, data = request('/api/interaction?id=fixture', cookie=cookie)
                assert status == (404 if role == 'blue' else 200)
                if status == 200:
                    view = json.loads(data)
                    assert view['schema'] == 'arcade-interaction-view/1'
                    assert [item['condition'] for item in view['interactions']] == list('UWMB')
                    assert view['interactions'][0]['request']['system']['status'] == 'not_recorded'
                    baseline = view['interactions'][-1]
                    assert baseline['request']['system']['content'][0]['status'] == 'withheld'
                    assert baseline['request']['messages'][0]['content'][0]['text'].startswith('How many days')
                    assert baseline['sources']['removed_count'] == 1
                    assert baseline['response']['status'] == 'withheld'
                    assert b'private' not in data and b'response_base64' not in data
                    if role == 'harness':
                        imported = json.loads(request('/api/verify', canonical(envelope), cookie)[2])
                        assert imported['interaction'] == view
                assert request('/api/interaction?id=owner-mismatch', cookie=cookie)[0] == (404 if role == 'red' else 400)
                assert request('/api/run', b'{}', cookie)[0] == 404
                assert request('/api/chat', b'{}', cookie)[0] == 404
                assert request('/api/verify', canonical(dict(envelope, snapshot_sha256='0' * 64)), cookie)[0] == 400
                assert request('/api/signout', b'{}', cookie)[0] == 200
                assert request('/api/session', cookie=cookie)[0] == 403
            assert evidence.read_bytes() == before
        finally:
            worker.terminate()
            worker.wait(timeout=10)
    print('PASS: three local roles, offline evidence and digest checks, read-only legacy data, no run or chat route.')


if __name__ == '__main__':
    main()
