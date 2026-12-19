import http.client
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from email.message import Message
from http.server import ThreadingHTTPServer

import cloud_members
import cloud_runs
import cloud_workspace


class SecurityTests(unittest.TestCase):
    def test_bounded_rejected_post_consumes_body_before_closing(self):
        app = SimpleNamespace(members=True, origin='https://arcade.test',
                              pipe_secret=None, member_context=Mock())
        handler = cloud_workspace.handler_for(app)
        for path, content_type in [('/api/imports', 'application/json'),
                                   ('/api/packages/import', 'application/zip')]:
            for header, value, reason in [
                    ('Origin', 'https://evil.test', 'Request origin rejected.'),
                    ('Host', 'evil.test', 'Request host rejected.'),
                    ('Content-Type', 'text/plain', 'Unsupported request content type.')]:
                with self.subTest(path=path, header=header):
                    request = object.__new__(handler)
                    request.path = path
                    request.headers = Message()
                    for key, item in [('Host', 'arcade.test'), ('Origin', app.origin),
                                      ('Content-Type', content_type), ('Content-Length', '80000')]:
                        request.headers[key] = item
                    request.headers.replace_header(header, value)
                    request.rfile = io.BytesIO(b'x' * 80000)
                    positions = []
                    request.send = Mock(side_effect=lambda *args: positions.append(request.rfile.tell()))
                    with patch.object(cloud_workspace.json, 'loads') as parse_json, \
                         patch.object(cloud_workspace.cloud_packages, 'inspect') as inspect_package:
                        request.do_POST()
                    request.send.assert_called_once_with(400, {'error': reason})
                    self.assertEqual(positions, [80000])
                    parse_json.assert_not_called()
                    inspect_package.assert_not_called()
        app.member_context.assert_not_called()

    def test_rejected_framing_and_oversize_bodies_are_not_read(self):
        handler = cloud_workspace.handler_for(SimpleNamespace())
        for headers in [[], [('Content-Length', '1'), ('Content-Length', '1')],
                        [('Content-Length', '1'), ('Transfer-Encoding', 'chunked')],
                        [('Content-Length', '-1')], [('Content-Length', '100001')]]:
            with self.subTest(headers=headers):
                request = object.__new__(handler)
                request.path = '/api/imports'
                request.headers = Message()
                for key, value in headers:
                    request.headers[key] = value
                request.rfile = Mock()
                request.send = Mock()
                request.do_POST()
                request.rfile.read.assert_not_called()
                self.assertEqual(request.send.call_args.args[0], 400)

    def test_host_case_default_port_and_duplicates(self):
        headers=Message();headers['Host']='ARCADE.TEST:443'
        self.assertTrue(cloud_workspace.valid_host(headers,'https://arcade.test'))
        headers['Host']='arcade.test'
        self.assertFalse(cloud_workspace.valid_host(headers,'https://arcade.test'))

    def test_legacy_schema_and_fast_revoke_reissue(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'members.db'
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE members(id TEXT PRIMARY KEY,name TEXT NOT NULL,roles TEXT NOT NULL,active INTEGER NOT NULL)')
                db.execute('INSERT INTO members VALUES (?,?,?,?)',('red01','Red','["red"]',1))
            db.close()
            with self.assertRaisesRegex(ValueError,'explicitly'):
                cloud_members.Members(path)
            members=cloud_members.Members(path,migrate=True)
            runs=cloud_runs.Runs(Path(directory)/'runs')
            app=cloud_workspace.Workspace(runs,members.roster(),'https://arcade.test',members=members)
            try:
                app.connections.connect('red01','old-test-key','chat',['chat'])
                app.documents['red01']=[{'text':'private'}]
                members.revoke('red01')
                token=members.issue('red01','Red',['red'])
                fresh=members.redeem(token)
                app.reconcile_members()
                self.assertFalse(app.connections.status('red01')['connected'])
                self.assertNotIn('red01',app.documents)
                self.assertEqual(members.authenticate(fresh),'red01')
                self.assertEqual(members.epochs()['red01'],1)
                epoch=members.authenticate_context(fresh)[1]
                def delayed_cache_write():
                    members.revoke('red01')
                    members.issue('red01','Red',['red'])
                    app.reconcile_members()
                    app.connections.connect('red01','stale-write-key','chat',['chat'])
                app.save_member_state('red01',epoch,fresh,delayed_cache_write)
                app.reconcile_members()
                self.assertFalse(app.connections.status('red01')['connected'])
            finally:runs.close()

    def test_native_host_framing_and_file_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            members=cloud_members.Members(Path(directory)/'members.db')
            token=members.redeem(members.issue('red01','Red',['red']))
            runs=cloud_runs.Runs(Path(directory)/'runs')
            app=cloud_workspace.Workspace(runs,members.roster(),'https://arcade.test',members=members)
            server=cloud_workspace.WorkspaceServer(('127.0.0.1',0),cloud_workspace.handler_for(app))
            thread=threading.Thread(target=server.serve_forever);thread.start()
            def call(route, data=None, host='arcade.test', extra=()):
                conn=http.client.HTTPConnection('127.0.0.1',server.server_port)
                body=json.dumps(data) if data is not None else None
                conn.putrequest('POST' if body is not None else 'GET',route,skip_host=True)
                for k,v in [('Host',host),('Origin','https://arcade.test'),('Content-Type','application/json'),('Cookie','__Host-arcade='+token)]+list(extra):conn.putheader(k,v)
                if body is not None:conn.putheader('Content-Length',str(len(body)))
                conn.endheaders(body.encode() if body else None)
                response=conn.getresponse();status=response.status;value=json.loads(response.read());conn.close();return status,value
            try:
                self.assertEqual(call('/api/session',host='attacker.test')[0],400)
                self.assertEqual(call('/api/upload-file',{'name':'ok.txt','text':'x'},extra=[('Content-Length','1')])[0],400)
                self.assertEqual(call('/api/upload-file',{'name':'ok.txt','text':'x'},extra=[('Transfer-Encoding','chunked')])[0],400)
                self.assertEqual(call('/api/upload-file',{'name':'ok.txt','text':'x'},extra=[('Transfer-Encoding','')])[0],400)
                for name,text in [('../x.txt','policy'),('payload.php','policy'),('big.txt','x'*12001)]:
                    self.assertEqual(call('/api/upload-file',{'name':name,'text':text})[0],400)
                self.assertEqual(call('/api/upload-file',{'name':'plain.txt','text':'<script>alert(1)</script>'})[0],200)
                self.assertEqual(call('/api/files')[1]['files'][0]['name'],'plain.txt')
                self.assertEqual(call('/api/session')[0],200)
            finally:server.shutdown();server.server_close();thread.join();runs.close()


if __name__=='__main__':unittest.main()
