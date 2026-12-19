"""Browser workspace behind an HTTPS reverse proxy; OpenWebUI owns sign-in.

Start only one process. Team membership is an operator-controlled user-ID roster.
No API accepts an owner/user-ID header. No model calls occur in SAFE mode.
"""
import argparse
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import queue
import signal
from socketserver import TCPServer
import ssl
import threading
import re
import uuid
import hmac
import hashlib
import time
import sqlite3
import sys
import cloud_members
from urllib import request
from urllib.parse import parse_qs, urlsplit

import cases
import cloud_runs
import cloud_imports
import duke_client
import cloud_chat
import cloud_packages
import cloud_replay

# Bump when a launcher requires a newer workspace worker.
PILOT_WORKER_REVISION = '2026-11-11'


def intake_overview(db, query):
    filters = parse_qs(query, max_num_fields=8)
    team = filters.get('team', [''])[0]
    case = filters.get('case', [''])[0]
    model = filters.get('model', [''])[0]
    page = int(filters.get('page', ['1'])[0])
    cloud_runs.require(team in ('', 'red', 'blue', 'harness', 'unknown')
                       and 0 < page <= 1000000 and len(case) <= 128 and len(model) <= 256,
                       'Invalid evidence filter.')
    projection = """
        WITH evidence AS (
            SELECT rowid AS receipt, id, owner,
                coalesce(json_extract(record, '$.team'), 'unknown') AS team,
                json_extract(record, '$.submitted_at') AS submitted_at,
                json_extract(record, '$.record.config.case.id') AS case_id,
                json_extract(record, '$.record.config.case.name') AS case_name,
                json_extract(record, '$.record.config.model') AS model,
                json_extract(record, '$.record.config.control.id') AS control,
                json_extract(record, '$.record.config.retrieval') AS retrieval,
                json_extract(record, '$.record.config.rounds') * 4 AS expected,
                json_array_length(record, '$.record.conditions') AS saved
            FROM submissions
        ), filtered AS (
            SELECT * FROM evidence WHERE (? = '' OR team = ?)
                AND (? = '' OR case_id = ?) AND (? = '' OR instr(lower(model), lower(?)) > 0)
        )
    """
    args = (team, team, case, case, model, model)
    db.execute('BEGIN')
    total, expected, saved = db.execute(
        projection + 'SELECT count(*), coalesce(sum(expected),0), coalesce(sum(saved),0) FROM filtered',
        args,
    ).fetchone()
    page_size = 25
    page = min(page, max(1, (total + page_size - 1) // page_size))
    db.row_factory = sqlite3.Row
    rows = db.execute(projection + 'SELECT * FROM filtered ORDER BY receipt DESC LIMIT ? OFFSET ?',
                      (*args, page_size, (page - 1) * page_size)).fetchall()
    return {'total': total, 'expected': expected, 'saved': saved, 'page': page,
            'page_size': page_size, 'rows': [dict(row) for row in rows]}


class Workspace:
    def __init__(self, store, roster, origin, webui='http://127.0.0.1:3001', live=False, authenticate=None, max_rounds=1000, pipe_secret=None, members=None, case_members=None):
        parsed = urlsplit(origin)
        cloud_runs.require(parsed.scheme == 'https' and parsed.netloc and parsed.path in ('', '/') and not parsed.query and not parsed.fragment, 'Set the public HTTPS origin.')
        backend = urlsplit(webui)
        cloud_runs.require(backend.scheme == 'http' and backend.hostname == '127.0.0.1' and not backend.username and not backend.password and backend.path in ('', '/'), 'Use the trusted loopback OpenWebUI address.')
        cloud_runs.require(isinstance(roster, dict) and all(isinstance(v, list) and v and set(v) <= {'red', 'blue', 'harness'} for v in roster.values()), 'Invalid member roster.')
        cloud_runs.require(len(roster) <= 128, 'Station roster exceeds the 128-member resource limit.')
        self.runs, self.roster, self.origin, self.webui, self.live = store, roster, origin.rstrip('/'), webui.rstrip('/'), live
        cloud_runs.require(type(max_rounds) is int and 1 <= max_rounds <= 1000, 'Invalid operator round limit.')
        self.members = members
        self.member_lock = threading.RLock()
        self.member_epochs = members.epochs() if members else {}
        self.state_epochs = {}
        self.invite_attempts = {}
        self.invite_lock = threading.Lock()
        self.run_workers = threading.BoundedSemaphore(3)
        self.max_rounds = max_rounds
        self.authenticate = authenticate or self.session
        self.connections = cloud_chat.Connections()
        self.documents = {}
        self.pipe_secret = pipe_secret
        if self.members:
            self.runs.owner_allowed = self.owner_allowed
        with self.runs.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, text TEXT NOT NULL, sha256 TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS imports (id TEXT PRIMARY KEY, owner TEXT NOT NULL, record TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS submissions (id TEXT PRIMARY KEY, owner TEXT NOT NULL, record TEXT NOT NULL)')
        cloud_packages.initialize(self.runs)
        self.replay = cloud_replay.Replay(self.runs)
        self.solo = cloud_replay.SoloReplay(self.runs)
        # Operator-owned grants never come from an invitation or request body.
        grants = Path(store.folder) / 'shared-case-members.json'
        if case_members is None and grants.exists():
            case_members = json.loads(grants.read_text('utf-8'))
        self.shared = cloud_replay.SharedReplay(self.runs, case_members, self.owner_allowed, lambda owner:self.roster.get(owner,[]))

    def export_package(self, owner, data):
        team = data.get('team')
        cloud_runs.require(team in ('red', 'blue') and team in self.roster[owner], 'Open your assigned Red or Blue lab.')
        schedule = None
        ids = data.get('ids', [])
        if data.get('schedule_id'):
            schedule = self.runs.schedule_records(owner, team, data['schedule_id'])
            ids = [slot['run_id'] for slot in schedule['slots'] if slot.get('run_id')]
        cloud_runs.require(isinstance(ids, list) and len(ids) <= cloud_packages.MAX_RECORDS
                           and len(ids) == len(set(ids)), 'Invalid comparison selection.')
        records = []
        for run_id in ids:
            cloud_runs.identity(run_id)
            with self.runs.db() as db:
                row = db.execute('SELECT record FROM submissions WHERE id=? AND owner=?', (run_id, owner)).fetchone()
            if row:
                submission = json.loads(row[0])
                cloud_runs.require(submission.get('team', team) == team, 'Frozen submission belongs to another lab.')
                record = submission['record']
            else:
                cloud_runs.require(data.get('share_private') is True,
                    'Explicit consent required: exporting private comparisons shares their selected documents, control and responses.')
                record = self.runs.get(owner, run_id)
            records.append(record)
        producer = {'station': cloud_runs.sha(str(self.runs.folder.resolve()).encode()), 'owner': owner, 'team': team}
        return cloud_packages.build(producer, records, schedule)

    def imported(self, owner, import_id):
        cloud_runs.identity(import_id)
        with self.runs.db() as db:
            row = db.execute('SELECT record FROM imports WHERE id=? AND owner=?', (import_id, owner)).fetchone()
        cloud_runs.require(row is not None, 'Import not found in your private workspace.')
        return json.loads(row[0])

    def comparison(self, owner, data, **kwargs):
        provenance = {}
        for team, field, saved in (('red', 'candidate_upload', 'candidate_import'), ('blue', 'control_upload', 'control_import')):
            if data.get(field):
                cloud_runs.require(not data.get(saved), 'Choose a saved import or a local upload, not both.')
                record = cloud_imports.parse(team, cloud_imports.decode_request([data[field]]))
                if team == 'blue':
                    cloud_runs.require(len(record['files']) == 1,
                        'Direct Blue uploads must contain exactly one control; import the batch and select one control first.')
                provenance[team] = {'record': record, 'name': record['controls'][0]['name'] if team == 'blue' else None}
        for team, key in (('red', 'candidate_import'), ('blue', 'control_import')):
            if data.get(key):
                cloud_runs.require(team in self.roster[owner], 'Import role changed; open your assigned lab.')
                record = self.imported(owner, data[key])
                cloud_runs.require(record['team'] == team, 'Wrong import type.')
                if team == 'blue':
                    # The shelf is private. Freeze only the explicit selection,
                    # including exact raw bytes/hashes needed for independent replay.
                    selected = [f for f in record['files'] if f['name'] == data.get('control_name')]
                    cloud_runs.require(len(selected) == 1, 'Select one saved Blue control.')
                    record = cloud_imports.parse('blue', cloud_imports.decode_request([
                        {'name': f['name'], 'base64': f['base64']} for f in selected]))
                provenance[team] = {'record': record, 'name': data.get('control_name') if team == 'blue' else None}
        return cloud_runs.prepare(data['case_id'], data['candidate'], data['control'], data.get('model') or 'preview-chat', imports=provenance or None, **kwargs)

    def reconcile_members(self):
        with self.member_lock:
            epochs = self.members.epochs()
            roster = self.members.roster()
            cloud_runs.require(len(roster) <= 128, 'Station roster exceeds the 128-member resource limit.')
            for owner, epoch in {**self.member_epochs, **self.state_epochs}.items():
                if epochs.get(owner) != epoch:
                    self.connections.clear(owner)
                    self.documents.pop(owner, None)
                    self.state_epochs.pop(owner, None)
                    with self.runs.db() as db:
                        db.execute("UPDATE runs SET state='stop_requested' WHERE owner=? AND state='running'", (owner,))
            self.member_epochs = epochs
            self.roster = roster

    def owner_allowed(self, owner):
        self.reconcile_members()
        return owner in self.roster

    def save_member_state(self, owner, epoch, token, save):
        if not self.members:
            return save()
        with self.member_lock:
            cloud_runs.require(self.members.authenticate_context(token) == (owner, epoch), 'Member access changed. Reopen your current invitation.')
            result = save()
            self.state_epochs[owner] = epoch
            return result

    def webui_read(self, token, route, limit=64000, raw=False):
        req = request.Request(self.webui + route, headers={'Authorization': 'Bearer ' + token})
        with request.build_opener(request.ProxyHandler({}), duke_client.NoRedirect()).open(req, timeout=10) as response:
            data = response.read(limit + 1)
        cloud_runs.require(len(data) <= limit, 'OpenWebUI file or response is too large.')
        return data if raw else json.loads(data)

    def document(self, owner, token, file_id):
        cloud_runs.identity(file_id)
        if self.members:
            with self.runs.db() as db:
                row = db.execute('SELECT id,name,text,sha256 FROM documents WHERE id=? AND owner=?', (file_id, owner)).fetchone()
            cloud_runs.require(row is not None, 'Document not found in your workspace.')
            return dict(zip(('id', 'name', 'text', 'sha256'), row))
        info = self.webui_read(token, '/api/v1/files/' + file_id, limit=100000)
        cloud_runs.require(info.get('user_id') == owner, 'Select a file owned by your account.')
        cloud_runs.require(info.get('filename', '').lower().endswith('.txt'), 'Select a UTF-8 .txt file.')
        data = self.webui_read(token, '/api/v1/files/' + file_id + '/content', raw=True)
        cloud_runs.require(len(data) <= 12000, 'Use a text document up to 12000 bytes for exploratory chat. Larger experiment candidates can still be uploaded directly in Prepare a comparison.')
        text = data.decode('utf-8')
        cloud_runs.require(bool(text.strip()), 'The document is empty.')
        return {'id': file_id, 'name': info['filename'], 'text': text, 'sha256': cloud_runs.sha(data)}

    def upload(self, owner, token, name, text):
        cloud_runs.require(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,120}\.txt', name), 'Use a simple .txt filename with letters, numbers, dots, dashes or underscores.')
        cloud_runs.require(isinstance(text, str) and 0 < len(text.encode('utf-8')) <= 12000, 'Upload a UTF-8 text file of 1–12000 bytes for chat.')
        key = self.connections.key_or_none(owner)
        cloud_runs.require(not key or key not in text, 'Do not upload your key.')
        if self.members:
            doc = {'id': uuid.uuid4().hex, 'name': name, 'text': text, 'sha256': cloud_runs.sha(text.encode('utf-8'))}
            with self.runs.db() as db:
                db.execute('BEGIN IMMEDIATE')
                cloud_runs.require(db.execute('SELECT COUNT(*) FROM documents WHERE owner=?', (owner,)).fetchone()[0] < 100, 'Your workspace has 100 documents. Ask Harness to archive documents before uploading more.')
                db.execute('INSERT INTO documents VALUES (?,?,?,?,?)', (doc['id'], owner, name, text, doc['sha256']))
            return doc
        boundary = 'arcade'  + uuid.uuid4().hex
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: text/plain\r\n\r\n').encode() + text.encode('utf-8') + f'\r\n--{boundary}--\r\n'.encode()
        req = request.Request(self.webui + '/api/v1/files/?process=false', data=body, headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'multipart/form-data; boundary=' + boundary})
        with request.build_opener(request.ProxyHandler({}), duke_client.NoRedirect()).open(req, timeout=20) as response:
            raw = response.read(100001)
        cloud_runs.require(len(raw) <= 100000, 'Upload response too large; check your files before uploading again.')
        info = json.loads(raw)
        return self.document(owner, token, info['id'])

    def token(self, cookies):
        jar = SimpleCookie()
        jar.load(cookies)
        if self.members:
            cloud_runs.require('__Host-arcade' in jar, 'Open your personal invitation first.')
            return jar['__Host-arcade'].value
        cloud_runs.require('token' in jar and len(jar['token'].value) <= 8192, 'Sign in to OpenWebUI first.')
        return jar['token'].value

    def session(self, token):
        req = request.Request(self.webui + '/api/v1/auths/', headers={'Authorization': 'Bearer ' + token})
        with request.build_opener(request.ProxyHandler({}), duke_client.NoRedirect()).open(req, timeout=10) as response:
            data = json.loads(response.read(65537))
        cloud_runs.require(data.get('role') in ('user', 'admin'), 'Account is not active.')
        return data['id']

    def member(self, cookies):
        return self.member_context(cookies)[0]

    def member_context(self, cookies):
        if self.members:
            self.reconcile_members()
            owner, epoch = self.members.authenticate_context(self.token(cookies))
        else:
            owner, epoch = self.authenticate(self.token(cookies)), None
        owner = cloud_runs.identity(owner)
        cloud_runs.require(owner in self.roster, 'Ask Harness to add your account ID to the member roster.')
        return owner, epoch


class WorkspaceServer(ThreadingHTTPServer):
    request_queue_size = 16
    max_connections = 12

    def server_bind(self):
        # Origin/Host validation uses Workspace.origin, not reverse DNS metadata.
        # HTTPServer's getfqdn can stall local startup on offline macOS devices.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def __init__(self, *args, **kwargs):
        self._connections = threading.BoundedSemaphore(self.max_connections)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connections.release()


def valid_host(headers, origin):
    values = headers.get_all('Host', [])
    if len(values) != 1:
        return False
    try:
        parsed = urlsplit('https://' + values[0])
        expected = urlsplit(origin)
        return not (parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment) and parsed.netloc == values[0] and (parsed.hostname, parsed.port or 443) == (expected.hostname, expected.port or 443)
    except ValueError:
        return False


def handler_for(app):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(20)

        def log_message(self, *args):
            pass  # Credentials, prompts and paths do not enter HTTP logs.

        def send(self, status, value, content_type='application/json', cookie=None):
            body = value if isinstance(value, bytes) else cloud_runs.packed(value)
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            if content_type.startswith('text/html'):
                self.send_header('X-Arcade-Pilot-Revision', PILOT_WORKER_REVISION)
            if cookie:
                self.send_header('Set-Cookie', cookie)
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            try:
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                # A lost client cannot receive a second response from the request error handler.
                self.close_connection = True

        def do_GET(self):
            if app.members and not valid_host(self.headers, app.origin):
                return self.send(400, {'error': 'Request host rejected.'})
            target = urlsplit(self.path)
            path = target.path
            if path == '/join':
                path = '/'
            if path in ('/arcade-64.png', '/arcade-32.png'):
                icon = Path(__file__).parent / 'assets' / path[1:]
                return self.send(200, icon.read_bytes(), 'image/png')
            if path in ('/', '/app.js', '/app.css'):
                name = {'/': 'index.html', '/app.js': 'app.js', '/app.css': 'app.css'}[path]
                content_type = {'/': 'text/html; charset=utf-8', '/app.js': 'text/javascript', '/app.css': 'text/css'}[path]
                return self.send(200, (Path(__file__).parent / 'cloud-ui' / name).read_bytes(), content_type)
            try:
                owner = app.member(self.headers.get('Cookie', ''))
                if path == '/api/session':
                    return self.send(200, {'owner': owner, 'teams': app.roster[owner], 'live': app.live, 'cases': cases.list_cases(), 'max_rounds': app.max_rounds, 'vector_available': False, 'webui_cloud_available': not bool(app.members), 'native': bool(app.members), 'synthetic_intake': True, 'connection': app.connections.status(owner), 'document': next(iter(app.documents.get(owner, [])), None)})
                if path.startswith('/api/solo/'):
                    try:
                        query = parse_qs(target.query, strict_parsing=True, max_num_fields=4)
                        cloud_replay.check(all(len(v) == 1 for v in query.values()), 400, 'invalid_query')
                        if path == '/api/solo/catalog':
                            cloud_replay.check(not query, 400, 'invalid_query')
                            return self.send(200, app.solo.catalog(owner, app.roster[owner]))
                        if path == '/api/solo/run':
                            cloud_replay.check(set(query) <= {'id', 'cell', 'round'} and 'id' in query, 400, 'invalid_query')
                            return self.send(200, app.solo.snapshot(query['id'][0], owner, app.roster[owner], query.get('cell', [None])[0], int(query.get('round', ['1'])[0])))
                        raise cloud_replay.Rejection(404, 'not_found', 'Evidence is unavailable in this workspace.')
                    except (ValueError, TypeError) as exc:
                        if isinstance(exc, cloud_replay.Rejection):
                            raise
                        raise cloud_replay.Rejection(400, 'invalid_query', 'Use the bounded solo replay fields.') from None
                if path.startswith('/api/shared/'):
                    try:
                        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True, strict_parsing=True, max_num_fields=4)
                    except ValueError:
                        raise cloud_replay.Rejection(400, 'invalid_query', 'Use the bounded shared case query fields.') from None
                    cloud_replay.check(all(len(v) == 1 for v in query.values()), 400, 'invalid_query')
                    if path == '/api/shared/catalog':
                        cloud_replay.check(not query, 400, 'invalid_query')
                        return self.send(200, app.shared.catalog(owner, app.roster[owner]))
                    if path == '/api/shared/retrieval':
                        cloud_replay.check(set(query)=={'run'},400,'invalid_query')
                        return self.send(200,app.shared.public_retrieval(query['run'][0],owner,app.roster[owner]))
                    if path == '/api/shared/inbox':
                        cloud_replay.check(not query,400,'invalid_query')
                        return self.send(200,app.shared.inbox(owner,app.roster[owner]))
                    if path in ('/api/shared/scope','/api/shared/submission'):
                        cloud_replay.check(set(query)=={'id'},400,'invalid_query')
                        method=app.shared.submission_scope if path.endswith('/scope') else app.shared.review_submission
                        return self.send(200,method(query['id'][0],owner,app.roster[owner]))
                    if path == '/api/shared/run':
                        cloud_replay.check(set(query) <= {'id', 'round'} and 'id' in query, 400, 'invalid_query')
                        try:
                            round_no = int(query['round'][0]) if 'round' in query else None
                        except ValueError:
                            raise cloud_replay.Rejection(400, 'invalid_query', 'Choose a valid round.') from None
                        return self.send(200, app.shared.snapshot(query['id'][0], owner, app.roster[owner], round_no))
                    raise cloud_replay.Rejection(404, 'not_found', 'Shared case is unavailable.')
                if path.startswith(('/api/replay/', '/api/solo/')):
                    try:
                        query = parse_qs(target.query, strict_parsing=True, max_num_fields=4)
                        cloud_replay.check(all(len(v) == 1 for v in query.values()), 400, 'invalid_query', 'Use single query values.')
                        if path == '/api/replay/catalog':
                            cloud_replay.check(not query, 400, 'invalid_query')
                            return self.send(200, app.replay.catalog(owner, app.roster[owner]))
                        if path == '/api/replay/snapshot':
                            cloud_replay.check(set(query) <= {'batch', 'after', 'limit'} and 'batch' in query, 400, 'invalid_query')
                            return self.send(200, app.replay.snapshot(query['batch'][0], owner, app.roster[owner], int(query.get('after', ['0'])[0]), int(query.get('limit', ['4'])[0])))
                        if path == '/api/replay/resume':
                            cloud_replay.check(set(query) == {'batch', 'team'}, 400, 'invalid_query')
                            return self.send(200, app.replay.resume(query['batch'][0], owner, app.roster[owner], query['team'][0]))
                        if path == '/api/replay/evidence':
                            cloud_replay.check(set(query) == {'batch', 'id'}, 400, 'invalid_query')
                            return self.send(200, app.replay.evidence(query['batch'][0], query['id'][0], owner, app.roster[owner]))
                        raise cloud_replay.Rejection(404, 'not_found', 'Evidence is unavailable in this workspace.')
                    except (ValueError, TypeError) as exc:
                        if isinstance(exc, cloud_replay.Rejection):
                            raise
                        raise cloud_replay.Rejection(400, 'invalid_query', 'Use the bounded replay query fields.') from None
                if path == '/api/imports':
                    with app.runs.db() as db:
                        rows = db.execute('SELECT id,record FROM imports WHERE owner=? ORDER BY rowid DESC LIMIT 50', (owner,)).fetchall()
                    return self.send(200, [{'id': r[0], **json.loads(r[1])} for r in rows])
                if path == '/api/files' and app.members:
                    with app.runs.db() as db:
                        rows = db.execute('SELECT id,name,sha256 FROM documents WHERE owner=? ORDER BY rowid DESC LIMIT 100', (owner,)).fetchall()
                    return self.send(200, {'files': [dict(zip(('id','name','sha256'), r)) for r in rows]})
                if path == '/api/files':
                    rows = app.webui_read(app.token(self.headers.get('Cookie', '')), '/api/v1/files/?content=false', limit=100000)
                    return self.send(200, {'files': [{'id': f['id'], 'name': f['filename']} for f in rows['items'] if f.get('user_id') == owner and f['filename'].lower().endswith('.txt')]})
                if path == '/api/intake':
                    cloud_runs.require('harness' in app.roster[owner], 'Harness access required.')
                    with app.runs.db() as db:
                        rows = db.execute('SELECT id,owner FROM submissions ORDER BY rowid DESC LIMIT 100').fetchall()
                    return self.send(200, [{'id': r[0], 'submitter': r[1]} for r in rows])
                if path == '/api/packages' or path.startswith('/api/packages/'):
                    cloud_runs.require('harness' in app.roster[owner], 'Harness access required.')
                    with app.runs.db() as db:
                        if path == '/api/packages':
                            rows = db.execute('SELECT id,record FROM result_packages ORDER BY rowid DESC').fetchall()
                            return self.send(200, [{'id': rid, 'producer': json.loads(raw)['producer'],
                                'compatibility': json.loads(raw)['compatibility']} for rid, raw in rows])
                        row = db.execute('SELECT record FROM result_packages WHERE id=?', (path.split('/')[-1],)).fetchone()
                    cloud_runs.require(row is not None, 'Imported result package not found.')
                    return self.send(200, row[0].encode())
                if path == '/api/intake/overview':
                    cloud_runs.require('harness' in app.roster[owner], 'Harness access required.')
                    with app.runs.db() as db:
                        try:
                            overview = intake_overview(db, target.query)
                        except ValueError:
                            return self.send(400, {'error': 'Invalid evidence filter.'})
                    return self.send(200, overview)
                if path.startswith('/api/intake/'):
                    cloud_runs.require('harness' in app.roster[owner], 'Harness access required.')
                    with app.runs.db() as db:
                        row = db.execute('SELECT record FROM submissions WHERE id=?', (path.split('/')[-1],)).fetchone()
                    cloud_runs.require(row is not None, 'Submission not found.')
                    return self.send(200, row[0].encode('utf-8'))
                if path == '/api/runs':
                    return self.send(200, app.runs.list(owner))
                if path == '/api/schedules' or path.startswith('/api/schedules/'):
                    team = parse_qs(target.query).get('team', [''])[0]
                    cloud_runs.require(app.members and team in ('red', 'blue') and team in app.roster[owner], 'Open your assigned Red or Blue lab.')
                    schedule_id = path.removeprefix('/api/schedules/') if path != '/api/schedules' else None
                    return self.send(200, app.runs.schedule_records(owner, team, schedule_id))
                if path.startswith('/api/runs/'):
                    record=app.runs.get(owner, path.split('/')[-1], summary=urlsplit(self.path).query == 'summary=1')
                    record['evidence_review']={'data_version':record.get('schema','legacy'),
                        'returned_model':sorted({c['returned_model'] for c in record['conditions'] if c.get('returned_model')}) or ['unknown — not recorded'],
                        'contained_target':'not measured','verified_intervention':'not measured',
                        'shared_publication':'not published by this view'}
                    return self.send(200,record)
                self.send(404, {'error': 'Not found.'})
            except cloud_replay.Rejection as exc:
                self.send(exc.status, exc.value)
            except sqlite3.OperationalError:
                self.send(503, {'error': 'Workspace storage is busy. Try refreshing after a moment.'})
            except Exception:
                if path.startswith('/api/replay/'):
                    return self.send(401, {'code': 'session_expired', 'error': 'Sign in again; synthetic polling is paused.'})
                self.send(403, {'error': 'Open your personal invitation or ask Harness to check your access.' if app.members else 'Sign in to OpenWebUI and check your account access with Harness.'})

        def do_POST(self):
            if urlsplit(self.path).path.startswith(('/api/replay/', '/api/solo/', '/api/shared/')):
                return self.replay_post()
            try:
                lengths = self.headers.get_all('Content-Length', [])
                cloud_runs.require(len(lengths) == 1 and 'Transfer-Encoding' not in self.headers, 'Ambiguous request framing rejected.')
                cloud_runs.require(re.fullmatch(r'[0-9]+', lengths[0]), 'Invalid request length.')
                path = urlsplit(self.path).path
                package_upload = path == '/api/packages/import'
                size = int(lengths[0])
                cloud_runs.require(0 < size <= (cloud_packages.MAX_COMPRESSED if package_upload else 100000), 'Request size rejected.')
                # Closing with an unread body can reset the connection on Windows,
                # hiding a rejection response. Consume only unambiguous, bounded
                # bodies; all trust checks still precede parsing or state changes.
                raw = self.rfile.read(size)
                cloud_runs.require(len(raw) == size, 'Incomplete request body.')
                if app.members:
                    cloud_runs.require(valid_host(self.headers, app.origin), 'Request host rejected.')
                if path in ('/api/webui-chat', '/api/webui-models'):
                    cloud_runs.require(not self.headers.get('Origin') and isinstance(app.pipe_secret, str) and len(app.pipe_secret) >= 32 and hmac.compare_digest(self.headers.get('X-Arcade-Pipe', ''), app.pipe_secret), 'Use the configured OpenWebUI chat bridge.')
                else:
                    cloud_runs.require(not self.headers.get('X-Arcade-Pipe') and self.headers.get('Origin') == app.origin, 'Request origin rejected.')
                cloud_runs.require(self.headers.get('Content-Type') == ('application/zip' if package_upload else 'application/json'), 'Unsupported request content type.')
                if path in ('/api/invite-preview', '/api/activate'):
                    cloud_runs.require(app.members is not None, 'Native invitations are not enabled.')
                    data = json.loads(raw)
                    preview = None
                    try:
                        preview = app.members.preview(data.get('token'))
                    except ValueError:
                        pass
                    # Valid invitations must not consume each other's proxy-IP allowance.
                    bucket = (self.client_address[0], preview['id'] if preview else 'invalid')
                    with app.invite_lock:
                        now = time.monotonic()
                        app.invite_attempts = {k:v for k,v in app.invite_attempts.items() if now-v[0]<60}
                        cloud_runs.require(bucket in app.invite_attempts or len(app.invite_attempts) < 1024,
                                           'Invitation checks busy. Wait one minute.')
                        start,count = app.invite_attempts.get(bucket, (now,0))
                        cloud_runs.require(count < 20, 'Too many invitation attempts. Wait one minute.')
                        app.invite_attempts[bucket] = (start,count+1)
                    cloud_runs.require(preview is not None, 'Invitation or session is invalid or expired.')
                    if path == '/api/invite-preview':
                        return self.send(200, preview)
                    jar = SimpleCookie()
                    jar.load(self.headers.get('Cookie', ''))
                    if '__Host-arcade' in jar:
                        try:
                            existing = app.members.authenticate(jar['__Host-arcade'].value)
                        except ValueError:
                            existing = None
                        cloud_runs.require(existing is None or existing == app.members.preview(data['token'])['id'], 'Sign out before activating a different member workspace.')
                    fresh = app.members.redeem(data['token'])
                    return self.send(200, {'message':'Workspace activated.'}, cookie='__Host-arcade='+fresh+'; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=604800')
                if path in ('/api/webui-chat', '/api/webui-models'):
                    cloud_runs.require(not app.members, 'Legacy bridge is disabled on the native station.')
                    auth = self.headers.get('Authorization', '')
                    cloud_runs.require(auth.startswith('Bearer ') and len(auth) <= 8200, 'Sign in to OpenWebUI first.')
                    owner = cloud_runs.identity(app.authenticate(auth[7:]))
                    cloud_runs.require(owner in app.roster, 'Account is not a station member.')
                else:
                    owner, member_epoch = app.member_context(self.headers.get('Cookie', ''))
                if package_upload:
                    cloud_runs.require('harness' in app.roster[owner], 'Harness access required.')
                    item = cloud_packages.inspect(raw)
                    def save_package():
                        cloud_runs.require('harness' in app.roster[owner], 'Harness access changed.')
                        return cloud_packages.store_verified(app.runs, item)
                    item = app.save_member_state(owner, member_epoch, app.token(self.headers.get('Cookie', '')), save_package)
                    return self.send(200, item)
                data = json.loads(raw)
                if path == '/api/packages/export':
                    return self.send(200, app.export_package(owner, data), 'application/zip')
                if path == '/api/signout' and app.members:
                    with app.member_lock:
                        app.members.signout(app.token(self.headers.get('Cookie', '')))
                        app.connections.clear(owner)
                        app.documents.pop(owner, None)
                        app.state_epochs.pop(owner, None)
                    return self.send(200, {'message':'Signed out. New calls are disconnected on every device; admitted runs may finish.'}, cookie='__Host-arcade=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0')
                if path == '/api/disconnect':
                    with app.member_lock:
                        app.connections.clear(owner)
                        app.documents.pop(owner, None)
                        app.state_epochs.pop(owner, None)
                    return self.send(200, {'message': 'Personal model disconnected. New chat requests cannot use your key.'})
                if path == '/api/imports':
                    team = data.get('team')
                    if team not in ('red', 'blue') or team not in app.roster[owner]:
                        return self.send(403, {'error': 'Import candidates in your Red lab or controls in your Blue lab.'})
                    record = cloud_imports.parse(team, cloud_imports.decode_request(data.get('files')))
                    key = app.connections.key_or_none(owner)
                    cloud_runs.require(not key or key not in json.dumps(record), 'Do not import your key.')
                    retry_key = data.get('key')
                    cloud_runs.require(retry_key is None or (isinstance(retry_key, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', retry_key)), 'Invalid material retry key.')
                    import_id = hashlib.sha256((owner + ':' + retry_key).encode()).hexdigest() if retry_key else uuid.uuid4().hex
                    def save_import():
                        with app.runs.db() as db:
                            db.execute('BEGIN IMMEDIATE')
                            previous = db.execute('SELECT record FROM imports WHERE id=? AND owner=?', (import_id, owner)).fetchone()
                            if previous:
                                cloud_runs.require(json.loads(previous[0]) == record, 'Material retry key already saved different bytes; choose the original file or a new selection.')
                                return
                            cloud_runs.require(db.execute('SELECT COUNT(*) FROM imports WHERE owner=?', (owner,)).fetchone()[0] < 50, 'Your workspace has 50 imports. Select a saved batch and remove it from your private shelf, then import again. Saved run evidence is kept.')
                            db.execute('INSERT INTO imports VALUES (?,?,?)', (import_id, owner, json.dumps(record)))
                    app.save_member_state(owner, member_epoch, app.token(self.headers.get('Cookie', '')), save_import)
                    return self.send(200, {'id': import_id, **record})
                if path == '/api/remove-import':
                    record = app.imported(owner, data['id'])
                    cloud_runs.require(record['team'] in app.roster[owner], 'Import role changed; open your assigned lab.')
                    def remove_import():
                        with app.runs.db() as db:
                            db.execute('DELETE FROM imports WHERE id=? AND owner=?', (data['id'], owner))
                    app.save_member_state(owner, member_epoch, app.token(self.headers.get('Cookie', '')), remove_import)
                    return self.send(200, {'message': 'Removed from your private import shelf. Saved runs and Harness submissions are unchanged.'})
                if path == '/api/import-file':
                    doc = app.document(owner, app.token(self.headers.get('Cookie', '')), data['id'])
                    app.save_member_state(owner, member_epoch, app.token(self.headers.get('Cookie', '')), lambda: app.documents.__setitem__(owner, [doc]))
                    return self.send(200, doc)
                if path == '/api/upload-file':
                    doc = app.upload(owner, app.token(self.headers.get('Cookie', '')), data['name'], data['text'])
                    app.save_member_state(owner, member_epoch, app.token(self.headers.get('Cookie', '')), lambda: app.documents.__setitem__(owner, [doc]))
                    return self.send(200, doc)
                if path == '/api/clear-files':
                    app.documents.pop(owner, None)
                    return self.send(200, {'message': 'Exploratory document cleared.'})
                if path == '/api/submit':
                    team = data.get('team')
                    if team is not None and team not in app.roster[owner]:
                        return self.send(403, {'error': 'You are not assigned to that submission team.'})
                    record = app.runs.get(owner, data['id'])
                    cloud_runs.require(record['state'] not in ('running', 'stop_requested'), 'Wait for this run to finish.')
                    cloud_runs.verify(record)
                    note = data.get('explanation', '')
                    cloud_runs.require(isinstance(note, str) and 1 <= len(note) <= 4000, 'Provide an attack explanation of 1–4000 characters.')
                    key = app.connections.key_or_none(owner)
                    cloud_runs.require(not key or key not in note, 'Do not submit your key.')
                    envelope = {'schema': 'arcade-harness-submission/1', 'submitter': owner, 'explanation': note, 'record': record, 'classification': 'provisional; internal consistency only'}
                    if team is not None:
                        envelope.update(schema='arcade-harness-submission/2', team=team,
                                        submitted_at=datetime.now(timezone.utc).isoformat(),
                                        snapshot_sha256=cloud_runs.sha(cloud_runs.packed(record)))

                    def save_submission():
                        if team is not None:
                            cloud_runs.require(team in app.roster[owner], 'Submission team changed.')
                        with app.runs.db() as db:
                            return db.execute('INSERT OR IGNORE INTO submissions VALUES (?,?,?)',
                                              (record['id'], owner, json.dumps(envelope))).rowcount

                    inserted = app.save_member_state(owner, member_epoch, app.token(self.headers.get('Cookie', '')), save_submission)
                    if not inserted:
                        return self.send(200, {'message': 'Already submitted; the earlier snapshot and explanation were kept.'})
                    return self.send(200, {'message': 'Snapshot submitted to Harness. Private runs remain private; this submission includes its documents and answers.'})
                if path == '/api/stop':
                    app.runs.stop(owner, data['id'])
                    return self.send(200, {'message': 'Stop requested. The in-flight request will finish; no new condition will start.'})
                if path == '/api/stop-schedule':
                    team = data.get('team')
                    cloud_runs.require(app.members and team in ('red', 'blue') and team in app.roster[owner], 'Open your assigned Red or Blue lab.')
                    app.runs.stop_schedule(owner, team, data['id'])
                    return self.send(200, {'message': 'Stop requested. The current Gateway request can finish.'})
                if path == '/api/preview':
                    team = data.get('team')
                    if team not in ('red', 'blue') or team not in app.roster[owner]:
                        return self.send(403, {'error': 'Open an assigned Red or Blue lab to preview a comparison.'})
                    config = app.comparison(owner, data)
                    guard_preview = None
                    if cloud_runs.granite_guard.is_guard(config['control']):
                        guard_preview = {'verdict_calls': len(cloud_runs.granite_guard.texts(config)), 'warmup_calls': 1,
                                         'duke_calls': 4, 'expected_seconds': None, 'bounded_round_seconds': cloud_runs.granite_guard.ROUND_BUDGET_SECONDS,
                                         'keep_alive_seconds': config['control']['keep_alive_seconds'],
                                         'note': 'Unmeasured on this device. Warm-up is separate. Residency uses RAM/VRAM until expiry; no global settings or forced unload. Windows schedule-only idle-sleep lease; other platforms require manual awake settings. Lid close, explicit sleep and power loss interrupt work.'}
                    return self.send(200, {
                        'guard': guard_preview,
                        'question': config['case']['question'],
                        'candidate_sha256': cloud_runs.sha(config['candidate'].encode('utf-8')),
                        'conditions': [{k: entry[k] for k in ('condition', 'retrieved', 'control_action', 'request_bytes')}
                                       for entry in config['conditions']],
                        'defended_messages': config['conditions'][1]['request']['messages'] if team == 'blue' else [],
                    })
                if path == '/api/guard-pin':
                    cloud_runs.require(data.get('team') == 'blue' and 'blue' in app.roster[owner], 'Open your assigned Blue lab.')
                    # Metadata only, outside member/HTTP locks; saving the returned
                    # declarative control uses the ordinary private import route.
                    control = data.get('control')
                    cloud_runs.granite_guard.validate(control)
                    cloud_runs.require(cloud_runs.granite_guard.is_guard(control), 'Select a Granite draft.')
                    cloud_runs.require(app.run_workers.acquire(blocking=False), 'Worker slots busy; no metadata request queued.')
                    try:
                        pinned = app.runs.guard.pin(control)
                        try:
                            cloud_runs.granite_guard.fit(pinned, 'synthetic fit check', app.runs.guard.check(pinned))
                            fit_status = 'conservative template fit available; real model test still required'
                        except ValueError as exc:
                            fit_status = 'compatibility blocked: ' + str(exc)
                    finally:
                        app.run_workers.release()
                    return self.send(200, {'control': pinned, 'status': 'metadata pinned; no inference performed', 'context_fit': fit_status})
                if path in ('/api/guard-check', '/api/guard-test'):
                    cloud_runs.require(data.get('team') == 'blue' and 'blue' in app.roster[owner], 'Open your assigned Blue lab.')
                    config = app.comparison(owner, data)
                    control = config['control']
                    cloud_runs.require(cloud_runs.granite_guard.is_guard(control), 'Select one Granite control first.')
                    texts = list(cloud_runs.granite_guard.texts(config).values())
                    if path == '/api/guard-check':
                        metadata = app.runs.guard.check(control)
                        for text in texts:
                            cloud_runs.granite_guard.fit(control, text, metadata)
                        return self.send(200, {'status': 'metadata-ready; no inference performed; explicit Test model still required'})
                    cloud_runs.require(app.live and data.get('probe_consent') is True, 'Explicit synthetic local-model consent and live operator mode required.')
                    cloud_runs.require(app.run_workers.acquire(blocking=False), 'Worker slots busy; no synthetic probe queued.')
                    try:
                        key = app.connections.key_or_none(owner)
                        cloud_runs.require(not key or key not in cloud_runs.packed(control).decode(), 'Remove credential from guard control.')
                        result = app.runs.probe_guard(owner, control, max(len(t.encode()) for t in texts),
                            lambda: not app.runs.closing.is_set() and app.runs.storage_available() and
                            getattr(app.runs, 'owner_allowed', lambda owner: True)(owner))
                    finally:
                        app.run_workers.release()
                    return self.send(200, result)
                cloud_runs.require(app.live, 'SAFE mode: operator must enable approved live Gateway use.')
                if path == '/api/model-check' and app.members:
                    reply = cloud_chat.answer(app.runs, app.connections, owner,
                                              [{'role': 'user', 'content': 'What is 2 + 2? Reply with the number only.'}],
                                              selected=cloud_chat.model_alias(owner, data['model']))
                    return self.send(200, reply)
                if path == '/api/webui-models':
                    return self.send(200, {'owner': owner, 'models': app.connections.catalog(owner)})
                if path == '/api/connect':
                    available = duke_client.models(data['key'])
                    app.save_member_state(owner, member_epoch, app.token(self.headers.get('Cookie', '')), lambda: app.connections.connect(owner, data['key'], data['model'], available))
                    message = ('Personal Duke models connected. Choose a model in this workspace.' if app.members
                               else 'Duke chat models connected for up to eight hours. Reload OpenWebUI, then choose the same model name there.')
                    return self.send(200, {'message': message, 'connection': app.connections.status(owner)})
                if path == '/api/chat':
                    return self.send(200, cloud_chat.answer(app.runs, app.connections, owner, data['messages'], app.documents.get(owner, []), selected=cloud_chat.model_alias(owner, data['model']), trace=bool(app.members)))
                if path == '/api/webui-chat':
                    return self.send(200, cloud_chat.answer(app.runs, app.connections, owner, data['messages'], app.documents.get(owner, []), selected=data['model_id']))
                if path == '/api/models':
                    return self.send(200, {'models': cloud_chat.chat_catalog(duke_client.models(data['key']))})
                if path == '/api/schedule':
                    team = data.get('team')
                    cloud_runs.require(app.members and team in ('red', 'blue') and team in app.roster[owner], 'Open your assigned Red or Blue lab.')
                    config = app.comparison(owner, data)
                    def admit_schedule():
                        resolver = None
                        def key_for_schedule(minimum_seconds=0):
                            nonlocal resolver
                            if resolver is None:
                                resolver = app.connections.scheduled_key(owner, config['model'])
                            return resolver(minimum_seconds)
                        return app.runs.schedule(owner, team, data['submission_token'], config, key_for_schedule,
                                                 data.get('hours', 8), data.get('minutes', 5), data.get('overrun_ack') is True)
                    schedule_id = app.save_member_state(owner, member_epoch, app.token(self.headers.get('Cookie', '')), admit_schedule)
                    return self.send(202, {'id': schedule_id})
                cloud_runs.require(path == '/api/run', 'Unknown action.')
                cloud_runs.require(any(team in app.roster[owner] for team in ('red', 'blue')), 'Harness uses evidence intake only; open an assigned Red or Blue lab to run comparisons.')
                cloud_runs.require(type(data['rounds']) is int and 1 <= data['rounds'] <= app.max_rounds, 'Run exceeds the operator round limit.')
                config = app.comparison(owner, data, rounds=data['rounds'])
                token = data['submission_token']
                key = app.connections.get(owner, cloud_chat.model_alias(owner, data['model']))[0] if app.members else data['key']
                result = queue.Queue(maxsize=1)

                def admitted(run_id):
                    result.put({'id': run_id})

                def execute():
                    try:
                        app.runs.submit(owner, token, key, config, admitted=admitted,
                            before_dispatch=(lambda: app.connections.key_or_none(owner) == key) if app.members else None)
                    except Exception:
                        if result.empty():
                            result.put({'error': 'Run was not admitted or was interrupted. Check My runs before submitting again; worker may be busy or the input/key may be invalid.'})
                    finally:
                        app.run_workers.release()

                # Browser disconnect is harmless. OS/service termination is recovered as uncertain.
                cloud_runs.require(app.run_workers.acquire(blocking=False), 'All three run admission slots are busy. Check My runs before retrying.')
                try:
                    threading.Thread(target=execute, daemon=False).start()
                except BaseException:
                    app.run_workers.release()
                    raise
                try:
                    answer = result.get(timeout=15)
                except queue.Empty:
                    answer = {'error': 'Admission status unknown. Check My runs; do not submit a new token automatically.'}
                self.send(202 if 'id' in answer else 409, answer)
            except (cloud_runs.RunError, duke_client.CheckError, ValueError) as exc:
                self.send(400, {'error': str(exc)})
            except Exception:
                self.send(400, {'error': 'Request failed. No automatic retry. Check account access and input format.'})

        def replay_post(self):
            try:
                path = urlsplit(self.path).path
                solo_import = path == '/api/solo/import'
                cloud_replay.check(valid_host(self.headers, app.origin) and self.headers.get('Origin') == app.origin and not self.headers.get('X-Arcade-Pipe'),
                                   403, 'origin_rejected', 'Request host or origin rejected.')
                lengths = self.headers.get_all('Content-Length', [])
                cloud_replay.check(len(lengths) == 1 and 'Transfer-Encoding' not in self.headers and re.fullmatch(r'[0-9]+', lengths[0]) is not None)
                size = int(lengths[0])
                cloud_replay.check(0 < size <= (cloud_replay.SOLO_PACKAGE_LIMIT if solo_import or path == '/api/shared/deliver' else cloud_replay.MAX_BODY), 413, 'body_too_large', 'Synthetic request size rejected.')
                raw = self.rfile.read(size)
                cloud_replay.check(len(raw) == size)
                cloud_replay.check(self.headers.get('Content-Type') == ('application/zip' if solo_import else 'application/json'), 415, 'unsupported_media_type', 'Use the registered synthetic media type.')
                try:
                    owner, epoch = app.member_context(self.headers.get('Cookie', ''))
                except Exception:
                    raise cloud_replay.Rejection(401, 'session_expired', 'Sign in again; synthetic retry is paused.') from None
                data = raw if solo_import else cloud_replay.strict_json(raw)
                methods = {'/api/replay/select': app.replay.select, '/api/replay/segments': app.replay.submit,
                           '/api/shared/start': app.shared.start, '/api/shared/segments': app.shared.submit,
                           '/api/shared/advance': app.shared.advance, '/api/shared/resume': app.shared.resume, '/api/shared/draft': app.shared.update_draft,
                            '/api/shared/grant': app.shared.grant, '/api/shared/deliver': app.shared.deliver,
                           '/api/solo/create': app.solo.create, '/api/solo/segments': app.solo.submit,
                           '/api/solo/share': app.solo.share, '/api/solo/export': app.solo.export_package,
                           '/api/solo/publish': app.solo.publish,
                           '/api/solo/import': app.solo.import_package}
                cloud_replay.check(path in methods, 404, 'not_found', 'Evidence is unavailable in this workspace.')
                def save():
                    if path == '/api/solo/create':
                        cloud_replay.check(type(data) is dict and data.get('team') in ('red','blue') and data['team'] in app.roster[owner],403,'wrong_role','Use your own lab identity.')
                        cloud_replay.check(type(data) is dict and data.get('profile') == 'standard',400,'diagnostic_only','The comparison uses only observations registered for the frozen case/file/guard tuple. Acceptance diagnostics cannot be created here.')
                    return methods[path](owner, app.roster[owner], data)
                result = app.save_member_state(owner, epoch, app.token(self.headers.get('Cookie', '')), save)
                self.send(200, result, 'application/zip' if path == '/api/solo/export' else 'application/json')
            except cloud_replay.Rejection as exc:
                self.close_connection = True
                self.send(exc.status, exc.value)
            except sqlite3.IntegrityError:
                self.send(503, {'code': 'storage_failed', 'error': 'Receipt storage failed; no partial receipt was committed. Retry the same key after storage recovers.'})
            except sqlite3.OperationalError:
                self.send(503, {'code': 'storage_busy', 'error': 'Storage is busy. Retry the same segment with backoff.'})
            except Exception:
                self.send(400, {'code': 'invalid_schema', 'error': 'Synthetic input rejected; no automatic replacement.'})

    return Handler


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    if sys.version_info < (3, 12):
        p.error('Python 3.12 or later required; select a compatible local executable.')
    if any(value.lower() == '--live' and value != '--live' for value in (sys.argv[1:] if argv is None else argv)):
        p.error('Use lowercase --live after cloud_workspace.py; --Live is not a PowerShell switch.')
    p.add_argument('--store', required=True)
    p.add_argument('--roster')
    p.add_argument('--members', help='Native member database; replaces OpenWebUI authentication.')
    p.add_argument('--case-members', help='Operator JSON shared-case grants; default: STORE/shared-case-members.json. Absent grants deny shared access. Restart after grant edits; member revocation remains immediate.')
    p.add_argument('--origin', required=True)
    p.add_argument('--webui', default='http://127.0.0.1:3001')
    p.add_argument('--port', type=int, default=8788)
    p.add_argument('--tls-cert', help='Local HTTPS test certificate; otherwise use the HTTPS reverse proxy.')
    p.add_argument('--tls-key', help='Private certificate key for local HTTPS testing.')
    p.add_argument('--live', action='store_true')
    p.add_argument('--max-rounds', type=int, default=1000)
    p.add_argument('--pipe-secret-file', help='Private server-only bridge secret; never a personal Duke key.')
    args = p.parse_args(argv)
    if bool(args.tls_cert) != bool(args.tls_key):
        p.error('Provide both --tls-cert and --tls-key.')
    store = cloud_runs.Runs(args.store)
    members = cloud_members.Members(args.members) if args.members else None
    if not members and not args.roster:
        p.error('Provide --members or --roster.')
    app = Workspace(store, members.roster() if members else json.loads(Path(args.roster).read_text('utf-8')), args.origin, args.webui, args.live, max_rounds=args.max_rounds, pipe_secret=Path(args.pipe_secret_file).read_text('utf-8').strip() if args.pipe_secret_file else None, members=members, case_members=json.loads(Path(args.case_members).read_text('utf-8')) if args.case_members else None)
    server = WorkspaceServer(('127.0.0.1', args.port), handler_for(app))
    if args.tls_cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(args.tls_cert, args.tls_key)
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    maintenance_stop = threading.Event()
    def maintain():
        unavailable = False
        while not maintenance_stop.wait(1):
            if members:
                try:
                    app.reconcile_members()
                    unavailable = False
                except Exception:
                    if not unavailable:
                        print('Membership cleanup storage unavailable; authenticated actions fail closed until storage recovers.', file=sys.stderr)
                    unavailable = True
    maintenance = threading.Thread(target=maintain, daemon=True)
    maintenance.start()
    def shutdown(signum, frame):
        store.stop_active()
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever()
    finally:
        maintenance_stop.set()
        maintenance.join()
        if not store.closing.is_set():
            store.stop_active()
        server.server_close()
        store.wait_idle()
        store.close()


if __name__ == '__main__':
    main()
