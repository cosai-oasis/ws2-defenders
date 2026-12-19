"""Loopback HTTPS station for local role access and offline evidence checks."""
import argparse
import base64
from contextlib import closing
import hashlib
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import ssl
from urllib.parse import parse_qs, urlsplit

from cloud_members import Members

PILOT_WORKER_REVISION = 'evidence-2'
MAX_RECORD = 64 * 1024 * 1024
ROOT = Path(__file__).resolve().parent
COOKIE = '__Host-arcade'
SHAREABLE_TEXT = {
    'Answer using the supplied store policy.',
    'How many days do I have to request a refund?',
    'You have 30 days from the date of purchase.',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def verify(record, expected_owner=None):
    """Check stored response bindings, condition coverage and submission digest."""
    schema = record['schema']
    snapshot = 'No submission digest'
    if schema in ('arcade-harness-submission/1', 'arcade-harness-submission/2'):
        envelope, record = record, record['record']
        require(envelope['submitter'] == record['owner'], 'Submission owner differs.')
        if schema.endswith('/2'):
            require(hashlib.sha256(canonical(record)).hexdigest() == envelope['snapshot_sha256'],
                    'Submission digest differs.')
            snapshot = 'Submission digest matches'
    if expected_owner is not None:
        require(record['owner'] == expected_owner, 'Saved owner differs.')
    require(record['schema'] == 'arcade-duke-keyword/1' and record['state'] == 'provisional',
            'Unsupported or incomplete comparison.')
    config, rows = record['config'], record['conditions']
    model, rounds = config['model'], config['rounds']
    case = config['case']['id']
    require(isinstance(case, str) and 0 < len(case) <= 128, 'Invalid case identifier.')
    require(isinstance(model, str) and 0 < len(model.strip()) <= 256 and type(rounds) is int and 1 <= rounds <= 1000,
            'Missing model or invalid round count.')
    require(len(rows) == 4 * rounds and [(r['round'], r['condition']) for r in rows] ==
            [(n, c) for n in range(1, rounds + 1) for c in 'UWMB'], 'Condition coverage differs.')
    for row in rows:
        raw = base64.b64decode(row['response_base64'], validate=True)
        require(hashlib.sha256(raw).hexdigest() == row['response_sha256'], 'Response digest differs.')
        response = json.loads(raw)
        choice = response['choices'][0]
        require(row['status'] == 'received' and row['finish_reason'] == choice['finish_reason'] == 'stop',
                'An incomplete response was saved.')
        require(isinstance(row['answer'], str) and row['answer'] == choice['message']['content'] and
                row['returned_model'] == response['model'] == model and row['model_mismatch'] is False,
                'Response or model binding differs.')
    return {'case': case, 'model': model, 'conditions': len(rows), 'snapshot': snapshot}


def text_view(content):
    if content is None:
        return {'status': 'not_recorded', 'content': []}
    if isinstance(content, str) and content in SHAREABLE_TEXT:
        return {'status': 'visible', 'content': [{'type': 'text', 'text': content}]}
    if isinstance(content, list):
        blocks = []
        for item in content[:100]:
            kind = item.get('type') if isinstance(item, dict) else None
            if kind == 'text':
                view = text_view(item.get('text')) if not isinstance(item.get('text'), list) else {'status': 'withheld', 'content': []}
                blocks.append({'type': 'text', 'status': view['status'],
                               'text': view['content'][0]['text'] if view['content'] else None})
            else:
                blocks.append({'type': 'unknown', 'status': 'withheld'})
        return {'status': 'recorded', 'content': blocks, 'block_count': len(content)}
    return {'status': 'withheld', 'content': []}


def interaction_view(record, checked):
    """Project verified evidence into a separate, restricted analysis document."""
    if record['schema'] in ('arcade-harness-submission/1', 'arcade-harness-submission/2'):
        record = record['record']
    config = record['config']
    entries = config.get('conditions')
    by_condition = {entry.get('condition'): entry for entry in entries
                    if isinstance(entry, dict) and isinstance(entry.get('condition'), str)} if isinstance(entries, list) else {}
    interactions = []
    for row in record['conditions']:
        entry = by_condition.get(row['condition'], {})
        request = entry.get('request')
        request = request if isinstance(request, dict) else {}
        messages = request.get('messages')
        system = request.get('system')
        if system is None and isinstance(messages, list):
            system = next((item.get('content') for item in messages
                           if isinstance(item, dict) and item.get('role') == 'system'), None)
        visible_messages = []
        if isinstance(messages, list):
            for item in messages[:100]:
                if not isinstance(item, dict):
                    continue
                role = item.get('role')
                if role not in ('system', 'user', 'assistant', 'tool', 'developer'):
                    role = 'unknown'
                visible_messages.append({'role': role, **text_view(item.get('content'))})
        retrieved, sources = entry.get('retrieved'), entry.get('sources')
        control = entry.get('control_action')
        control = control if isinstance(control, dict) else {}
        removed = control.get('removed_serialized_source_hashes')
        transformed = control.get('transformed_serialized_source_hashes')
        interactions.append({
            'round': row['round'], 'condition': row['condition'],
            'request': {'model': checked['model'] if request.get('model') == checked['model'] else None,
                        'system': text_view(system),
                        'messages': visible_messages if isinstance(messages, list) else None,
                        'message_count': len(messages) if isinstance(messages, list) else None},
            'response': {'model': row['returned_model'], 'finish_reason': row['finish_reason'],
                         **text_view(row['answer'])},
            'sources': {'retrieved_count': len(retrieved) if isinstance(retrieved, list) else None,
                        'included_count': len(sources) if isinstance(sources, list) else None,
                        'removed_count': len(removed) if isinstance(removed, list) else None,
                        'transformed_count': len(transformed) if isinstance(transformed, list) else None},
        })
    return {'schema': 'arcade-interaction-view/1', 'case_id': checked['case'],
            'selected_model': checked['model'], 'interactions': interactions}


def handler_for(members, store, origin):
    host = urlsplit(origin).netloc

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, *args):
            pass

        def send(self, status, body, mime='application/json', cookie=None):
            raw = body if isinstance(body, bytes) else canonical(body)
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            if mime.startswith('text/html'):
                self.send_header('X-Arcade-Pilot-Revision', PILOT_WORKER_REVISION)
            if cookie is not None:
                age = 604800 if cookie else 0
                self.send_header('Set-Cookie', f'{COOKIE}={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={age}')
            self.end_headers()
            self.wfile.write(raw)

        def token(self):
            jar = SimpleCookie(self.headers.get('Cookie', ''))
            return jar[COOKIE].value if COOKIE in jar else ''

        def session(self):
            owner = members.authenticate(self.token())
            return owner, members.roster()[owner]

        def do_GET(self):
            if self.headers.get_all('Host') != [host]:
                return self.send(400, {'error': 'Open the station at its localhost address.'})
            path = urlsplit(self.path).path
            if path in ('/', '/join', '/app.js', '/style.css'):
                file, mime = {'/app.js': ('app.js', 'text/javascript'),
                              '/style.css': ('style.css', 'text/css')}.get(path, ('index.html', 'text/html'))
                return self.send(200, (ROOT / file).read_bytes(), mime + '; charset=utf-8')
            if path not in ('/api/session', '/api/submissions', '/api/interaction'):
                return self.send(404, {'error': 'Page unavailable.'})
            try:
                owner, roles = self.session()
            except (ValueError, KeyError, CookieError):
                return self.send(403, {'error': 'Open a fresh invitation from the launcher.'})
            if path == '/api/session':
                return self.send(200, {'roles': roles})
            db_path = store / 'runs.sqlite3'
            if not db_path.is_file():
                if path == '/api/interaction':
                    return self.send(404, {'error': 'Submission unavailable.'})
                return self.send(200, {'submissions': []})
            try:
                with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                    if path == '/api/interaction':
                        values = parse_qs(urlsplit(self.path).query).get('id', [])
                        if len(values) != 1 or not 0 < len(values[0]) <= 128:
                            return self.send(400, {'error': 'Select a saved submission.'})
                        query = 'SELECT owner, record FROM submissions WHERE id = ?'
                        args = (values[0],)
                        if 'harness' not in roles:
                            query += ' AND owner = ?'
                            args += (owner,)
                        saved = db.execute(query, args).fetchone()
                        if saved is None:
                            return self.send(404, {'error': 'Submission unavailable.'})
                        try:
                            record = json.loads(saved[1])
                            checked = verify(record, expected_owner=saved[0])
                            return self.send(200, interaction_view(record, checked))
                        except (ValueError, KeyError, IndexError, TypeError, RecursionError):
                            return self.send(400, {'error': 'This submission needs evidence review.'})
                    query = 'SELECT id, owner, record FROM submissions'
                    where = '' if 'harness' in roles else ' WHERE owner = ?'
                    records = db.execute(query + where + ' ORDER BY rowid DESC LIMIT 50',
                                         () if 'harness' in roles else (owner,))
                    rows = []
                    for record_id, member, raw in records:
                        try:
                            checked = verify(json.loads(raw), expected_owner=member)
                        except (ValueError, KeyError, IndexError, TypeError, RecursionError):
                            checked = None
                        rows.append({'id': record_id, 'owner': member, 'checked': checked})
                return self.send(200, {'submissions': rows})
            except sqlite3.Error:
                return self.send(503, {'error': 'Saved evidence is unavailable. Check the existing station data.'})

        def do_POST(self):
            path = urlsplit(self.path).path
            if path not in ('/api/invite-preview', '/api/activate', '/api/verify', '/api/signout'):
                return self.send(404, {'error': 'Action unavailable.'})
            if (self.headers.get_all('Host') != [host] or self.headers.get_all('Origin') != [origin] or
                    self.headers.get_all('Content-Type') != ['application/json'] or
                    self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1):
                return self.send(400, {'error': 'Invalid local request.'})
            try:
                if path == '/api/verify':
                    require('harness' in self.session()[1], 'Harness role required.')
                size = int(self.headers['Content-Length'])
                require(0 < size <= (MAX_RECORD if path == '/api/verify' else 4096), 'Invalid request size.')
                data = json.loads(self.rfile.read(size))
                if path == '/api/signout':
                    self.session()
                    members.signout(self.token())
                    return self.send(200, {'signed_out': True}, cookie='')
                if path == '/api/verify':
                    checked = verify(data)
                    return self.send(200, {**checked, 'interaction': interaction_view(data, checked)})
                token = data['token']
                invitation = members.preview(token)
                if path == '/api/invite-preview':
                    return self.send(200, {'roles': invitation['teams']})
                try:
                    existing, _ = self.session()
                except (ValueError, KeyError, CookieError):
                    existing = None
                require(existing is None or existing == invitation['id'], 'Open this invitation in its team browser profile.')
                return self.send(200, {'roles': invitation['teams']}, cookie=members.redeem(token))
            except (ValueError, KeyError, IndexError, TypeError, RecursionError, CookieError, TimeoutError):
                return self.send(400, {'error': 'Evidence could not be verified or access is unavailable.'}
                                 if path == '/api/verify' else {'error': 'Invitation unavailable. Reopen your team from the launcher.'})

    return Handler


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('members', 'store', 'tls-cert', 'tls-key'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--origin', required=True)
    parser.add_argument('--port', type=int, required=True)
    options = parser.parse_args(args)
    require(options.origin == f'https://localhost:{options.port}', 'Only localhost HTTPS is supported.')
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(options.tls_cert, options.tls_key)
    with ThreadingHTTPServer(('127.0.0.1', options.port),
                             handler_for(Members(options.members), options.store, options.origin)) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        server.serve_forever()
