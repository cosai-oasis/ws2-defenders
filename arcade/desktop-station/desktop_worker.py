"""Existing workspace execution with a desktop-only authenticated control seam."""
import hmac
import json
import os
import secrets
import ssl
import threading
import time
from urllib.parse import urlsplit

from desktop_backend import APP, Backend, lease, process_birth, revision, save
import cloud_members
import cloud_runs
import cloud_workspace


def idle_shutdown(app):
    """Called under the admission gate; closing prevents subsequent admission."""
    with app.runs._mutex:
        if app.runs._active or app.runs._scheduled:
            raise ValueError('Experiments or schedules are active. Stop them in the workspace and wait; the worker was left running.')
        with app.runs.db() as db:
            active = sum(db.execute(f"SELECT count(*) FROM {table} WHERE state IN ('running','stop_requested')").fetchone()[0]
                         for table in ('runs', 'schedules'))
        if active:
            raise ValueError('Saved work is active. Inspect workspace recovery; the worker was left running.')
        app.runs.closing.set()


def serve(state, fixture=None):
    backend = Backend(state, fixture)
    c = backend.initialize()
    if not backend.certificate_ready():
        raise ValueError('Local HTTPS certificate is incomplete.')
    with lease(backend.state / 'desktop-worker.lock'):
        runs = cloud_runs.Runs(backend.state / 'runs')
        members = cloud_members.Members(backend.state / 'members.sqlite3')
        for role in ('red', 'blue', 'harness'):
            members.issue(role, role.title() + ' local experiment', [role])
        app = cloud_workspace.Workspace(runs, members.roster(), c['origin'], live=c['live'], max_rounds=1000, members=members)
        identity = {'app': APP, 'revision': revision(), 'state_id': c['state_id'], 'pid': os.getpid(),
                    'birth': process_birth(os.getpid()), 'instance': secrets.token_hex(32)}
        gate = threading.RLock()
        handoffs = {}
        base = cloud_workspace.handler_for(app)

        class Handler(base):
            def do_GET(self):
                if self.path.startswith('/__desktop/open/'):
                    with gate:
                        token = self.path.removeprefix('/__desktop/open/')
                        item = handoffs.pop(token, None)
                        if (not cloud_workspace.valid_host(self.headers, app.origin) or not item
                                or time.monotonic() > item[1] or runs.closing.is_set()):
                            return self.send(403, {'error': 'Local workspace link expired. Use Open workspace in the launcher.'})
                        role = item[0]
                        session = members.redeem(members.issue(role, role.title() + ' local experiment', [role]))
                        self.send_response(303)
                        self.send_header('Location', '/')
                        self.send_header('Set-Cookie', f'__Host-arcade={session}; Secure; HttpOnly; SameSite=Strict; Path=/')
                        self.send_header('Cache-Control', 'no-store')
                        self.send_header('Referrer-Policy', 'no-referrer')
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                        return
                super().do_GET()

            def do_POST(self):
                with gate:
                    if urlsplit(self.path).path != '/__desktop/control':
                        if runs.closing.is_set():
                            return self.send(503, {'error': 'Worker is stopping; reopen the launcher.'})
                        return super().do_POST()
                    if (not cloud_workspace.valid_host(self.headers, app.origin) or self.headers.get('Origin')
                            or not hmac.compare_digest(self.headers.get('X-Desktop-Control', ''), c['secret'])):
                        return self.send(403, {'error': 'Desktop control authorization rejected.'})
                    try:
                        if ('Transfer-Encoding' in self.headers or len(self.headers.get_all('Content-Length', [])) != 1
                                or self.headers.get('Content-Type') != 'application/json'):
                            raise ValueError('Control framing rejected.')
                        size = int(self.headers['Content-Length'])
                        if not 0 < size <= 4096:
                            raise ValueError('Control size rejected.')
                        data = json.loads(self.rfile.read(size))
                        if any(data.get('expected', {}).get(k) != v for k, v in identity.items()):
                            raise ValueError('App/version/state/worker identity mismatch.')
                        result = dict(identity, running=True, active=len(runs._active) + len(runs._scheduled), live=app.live)
                        action = data['action']
                        if action == 'stop':
                            if data.get('instance') != identity['instance']:
                                raise ValueError('Worker instance changed; refresh status.')
                            idle_shutdown(app)
                            self.send(200, result)
                            threading.Thread(target=server.shutdown, daemon=True).start()
                            return
                        if action == 'open':
                            role = data.get('role')
                            if role not in ('red', 'blue', 'harness') or runs.closing.is_set():
                                raise ValueError('Choose a local role in the running launcher.')
                            now = time.monotonic()
                            for token, (_, expiry) in list(handoffs.items()):
                                if expiry < now:
                                    del handoffs[token]
                            if len(handoffs) >= 16:
                                raise ValueError('Too many unopened windows. Wait 30 seconds.')
                            token = secrets.token_urlsafe(32)
                            handoffs[token] = (role, now + 30)
                            result['url'] = c['origin'] + '/__desktop/open/' + token
                        elif action != 'status':
                            raise ValueError('Unknown desktop control action.')
                        self.send(200, result)
                    except (ValueError, KeyError, TypeError):
                        self.send(409, {'error': 'Action refused. Active work, changed identity or invalid input; refresh status and stop schedules in the workspace before idle shutdown.'})

        server = cloud_workspace.WorkspaceServer(('127.0.0.1', c['port']), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(backend.state / 'localhost.pem', backend.state / 'localhost-key.pem')
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        save(backend.state / 'worker.json', identity)
        try:
            server.serve_forever(poll_interval=.1)
        finally:
            server.server_close()
            runs.wait_idle()
            runs.close()
