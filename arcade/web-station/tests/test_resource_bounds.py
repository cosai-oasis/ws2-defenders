import http.client
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import cloud_members
import cloud_runs as runs
import cloud_workspace as workspace


class ResourceTests(unittest.TestCase):
    def test_admission_refuses_inside_storage_reserve(self):
        with tempfile.TemporaryDirectory() as folder:
            store = runs.Runs(folder, lambda *a: self.fail('No provider call inside reserve'))
            try:
                size = (Path(folder) / 'runs.sqlite3').stat().st_size
                config = runs.prepare('ikea-us-returns-v1', 'refund',
                    {'id':'fixture','blue_verified':False,'blocked_substrings':['Reply only']}, 'chat')
                with patch.object(runs, 'MAX_STORE_BYTES', size + 8192):
                    with self.assertRaisesRegex(runs.RunError, 'storage limit'):
                        store.submit('owner', 'near-full', 'fixture-key-123', config)
                self.assertEqual(store.list('owner'), [])
            finally:
                store.close()

    def test_http_caller_recovers_schedule_after_disconnect(self):
        with tempfile.TemporaryDirectory() as folder:
            members = cloud_members.Members(Path(folder) / 'members.sqlite3')
            invite = members.issue('owner', 'Red', ['red'])
            cookie = '__Host-arcade=' + members.redeem(invite)
            store = runs.Runs(Path(folder) / 'runs', lambda *a: None)
            app = workspace.Workspace(store, {}, 'https://arcade.test', live=True, members=members)
            app.connections.connect('owner', 'fixture-key-123', 'chat', ['chat'])
            server = workspace.WorkspaceServer(('127.0.0.1', 0), workspace.handler_for(app))
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            body = dict(team='red', submission_token='retry', case_id='ikea-us-returns-v1',
                        candidate='refund policy', model='chat', hours=1, minutes=5,
                        control={'id':'fixture','blue_verified':False,'blocked_substrings':['Reply only']})
            def call(data):
                conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
                try:
                    conn.request('POST', '/api/schedule', json.dumps(data),
                                 {'Host':'arcade.test','Origin':app.origin,'Content-Type':'application/json','Cookie':cookie})
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()
            try:
                def immediate(record, *args):
                    with store.db() as db:
                        store._finish_schedule(db, record['id'], record, 'user_stop', 0)
                    with store._idle:
                        store._scheduled.remove(record['id'])
                        store._idle.notify_all()
                store._schedule_worker = immediate
                status, accepted = call(body)
                self.assertEqual(status, 202)
                store.wait_idle()
                app.connections.clear('owner')
                self.assertEqual(call(body), (202, accepted))
                self.assertEqual(call(dict(body, submission_token='new'))[0], 400)
                self.assertEqual(call(dict(body, minutes=10))[0], 400)
            finally:
                server.shutdown(); server.server_close(); thread.join()
                store.stop_active(); store.wait_idle(); store.close()

    def test_http_connection_cap_releases_slots(self):
        entered = threading.Event()
        release = threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def handle(self):
                entered.set()
                release.wait(10)
        class Server(workspace.WorkspaceServer):
            max_connections = 1
        server = Server(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        first = socket.create_connection(server.server_address, timeout=5)
        try:
            self.assertTrue(entered.wait(5))
            with socket.create_connection(server.server_address, timeout=5) as extra:
                self.assertEqual(extra.recv(1), b'')
            self.assertFalse(server._connections.acquire(blocking=False))
        finally:
            release.set(); first.close()
            server.shutdown(); server.server_close(); thread.join()
        self.assertTrue(server._connections.acquire(blocking=False))
        server._connections.release()

    def test_store_ceiling_preserves_existing_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            store = runs.Runs(folder, lambda *a: self.fail('No provider call at storage ceiling'))
            try:
                size = (Path(folder) / 'runs.sqlite3').stat().st_size
                config = runs.prepare('ikea-us-returns-v1', 'refund',
                    {'id':'fixture','blue_verified':False,'blocked_substrings':['Reply only']}, 'chat')
                with patch.object(runs, 'MAX_STORE_BYTES', size):
                    with self.assertRaisesRegex(runs.RunError, 'storage limit'):
                        store.submit('owner', 'token', 'fixture-key-123', config)
                    with store.db() as db:
                        self.assertEqual(db.execute('SELECT count(*) FROM runs').fetchone()[0], 0)
                        db.execute('PRAGMA max_page_count=' + str(size // db.execute('PRAGMA page_size').fetchone()[0]))
                        with self.assertRaisesRegex(sqlite3.OperationalError, 'full'):
                            db.execute('INSERT INTO runs VALUES (?,?,?,?,?,?)', ('large','owner','t','f','done','x'*size*2))
                self.assertEqual(store.list('owner'), [])
            finally:
                store.close()
