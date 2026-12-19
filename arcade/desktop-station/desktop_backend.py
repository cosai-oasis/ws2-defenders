"""Private local desktop state and verified, signal-free worker control."""
from contextlib import contextmanager
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import time

ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent.parent))
WEB = ROOT / 'web-station'
if str(WEB) not in sys.path:
    sys.path.insert(0, str(WEB))
APP = 'arcade-experiment-desktop/1'


def default_state():
    if sys.platform == 'win32':
        return Path(os.environ['LOCALAPPDATA']) / 'ARCADE-Experiment-Desktop'
    if sys.platform == 'darwin':
        return Path.home() / 'Library/Application Support/ARCADE-Experiment-Desktop'
    return Path.home() / '.local/share/arcade-experiment-desktop'


def revision():
    digest = sha256()
    if getattr(sys, 'frozen', False):
        with Path(sys.executable).open('rb') as executable:
            for block in iter(lambda: executable.read(1024 * 1024), b''):
                digest.update(block)
    for folder in (ROOT / 'desktop-station', WEB):
        for path in sorted(folder.rglob('*')):
            if path.is_file() and path.suffix in ('.py', '.js', '.html', '.css', '.json', '.txt') and 'tests' not in path.parts:
                digest.update(path.relative_to(ROOT).as_posix().encode())
                digest.update(path.read_bytes())
    return digest.hexdigest()


def safe_path(path):
    path = Path(path).absolute()
    for parent in (path, *path.parents):
        if parent.is_symlink() or (hasattr(parent, 'is_junction') and parent.is_junction()):
            raise ValueError('App state cannot use a link or junction. Choose a private ordinary folder.')
    return path


def private_directory(path):
    path = safe_path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    if os.name == 'nt':
        import csv
        result = subprocess.run(['whoami.exe', '/user', '/fo', 'csv', '/nh'], capture_output=True, text=True, check=True)
        sid = next(csv.reader([result.stdout.strip()]))[1]
        subprocess.run(['icacls.exe', str(path), '/inheritance:r', '/grant:r', f'*{sid}:(OI)(CI)F'],
                       capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    return path


def save(path, value):
    temporary = path.with_name(path.name + '.' + secrets.token_hex(8) + '.tmp')
    with temporary.open('x', encoding='utf-8') as stream:
        json.dump(value, stream)
    os.replace(temporary, path)


@contextmanager
def lease(path):
    with path.open('a+b') as stream:
        stream.seek(0)
        if stream.read(1) == b'':
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError('Another launcher is managing this app. Wait, then refresh status.') from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def worker_command(state, frozen=None, executable=None):
    frozen = getattr(sys, 'frozen', False) if frozen is None else frozen
    return [executable or sys.executable, *([] if frozen else [str(ROOT / 'desktop-station/launcher.py')]),
            '--worker', '--state', str(state)]


def process_birth(pid):
    if os.name == 'nt':
        import station_ops
        try:
            with station_ops.windows_process(pid) as (api, handle, birth):
                import ctypes
                from ctypes import wintypes
                code = wintypes.DWORD()
                api.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
                if not api.GetExitCodeProcess(handle, ctypes.byref(code)):
                    raise ctypes.WinError(ctypes.get_last_error())
                return birth if code.value == 259 else None
        except OSError as exc:
            if exc.winerror == 87:  # process no longer exists
                return None
            raise ValueError('Cannot inspect the recorded worker process; no stop/start attempted.') from exc
    result = subprocess.run(['/bin/ps', '-p', str(int(pid)), '-o', 'lstart='], capture_output=True, text=True, check=False)
    if result.returncode == 1 and not result.stdout.strip():
        return None
    if result.returncode:
        raise ValueError('Cannot inspect the recorded worker process.')
    return result.stdout.strip()


class Backend:
    def __init__(self, state=None, fixture=None):
        self.state = safe_path(state or default_state())
        self.fixture = fixture
        self._recognized_config = None

    def initialize(self):
        self._recognized_config = None
        created = not self.state.exists()
        if created:
            private_directory(self.state)
        config = self.state / 'app.json'
        if not config.exists():
            if not created or any(self.state.iterdir()):
                raise ValueError('The app folder contains unrecognized data. Nothing was changed; choose a new private folder.')
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0))
                port = probe.getsockname()[1]
            if port in (8446, 8447):
                raise ValueError('Chosen port conflicts with another ARCADE app. Retry setup.')
            save(config, {'app': APP, 'state_id': secrets.token_hex(24), 'secret': secrets.token_urlsafe(48),
                          'port': port, 'origin': f'https://localhost:{port}', 'role': 'red', 'live': False,
                          'fixture': bool(self.fixture)})
        config_bytes = config.read_bytes()
        self.config = json.loads(config_bytes)
        c = self.config
        if (c.get('app') != APP or type(c.get('port')) is not int or not 1024 <= c['port'] <= 65535
                or c['port'] in (8446, 8447) or c.get('origin') != f"https://localhost:{c['port']}"
                or len(c.get('secret', '')) < 48 or len(c.get('state_id', '')) != 48
                or c.get('fixture') != bool(self.fixture)):
            raise ValueError('App state identity/configuration does not match. No existing data was replaced.')
        self._recognized_config = config_bytes
        return c

    def certificate_ready(self):
        paths = [self.state / name for name in ('localhost.pem', 'localhost-key.pem', 'arcade-local-ca.pem')]
        present = [p.is_file() and not p.is_symlink() for p in paths]
        if any(p.exists() for p in paths) and not all(present):
            raise ValueError('Local HTTPS certificate set is incomplete. Existing files were preserved; request repair before retrying.')
        if all(present):
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*map(str, paths[:2]))
        return all(present)

    def provision(self):
        if self.certificate_ready():
            return
        if self.fixture:
            # Only an explicit test-only fixture argument enables this path.
            import shutil
            for name in ('localhost.pem', 'localhost-key.pem', 'arcade-local-ca.pem'):
                shutil.copyfile(Path(self.fixture) / name, self.state / name)
        else:
            from platform_tls import provision
            provision(self.state)
        if not self.certificate_ready():
            raise ValueError('Local HTTPS setup did not finish. Approve setup and retry.')

    def control(self, action, **fields):
        c = self.config
        record = json.loads((self.state / 'worker.json').read_text('utf-8'))
        expected_fields = dict(record, app=APP, revision=revision(), state_id=c['state_id'])
        if self.fixture:
            context = ssl.create_default_context(cafile=str(self.state / 'arcade-local-ca.pem'))
            context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        elif sys.platform == 'darwin':
            from mac_desktop_tls import local_context
            context = local_context(self.state / 'localhost.pem')
        else:
            context = ssl.create_default_context()
        conn = http.client.HTTPSConnection('localhost', c['port'], timeout=4, context=context)
        try:
            conn.connect()
            expected = ssl.PEM_cert_to_DER_cert((self.state / 'localhost.pem').read_text('ascii'))
            if conn.sock.getpeercert(binary_form=True) != expected:
                raise ValueError('The local port belongs to another certificate. No process was stopped.')
            conn.request('POST', '/__desktop/control', json.dumps({'action': action, 'expected': expected_fields, **fields}),
                         {'Content-Type': 'application/json', 'X-Desktop-Control': c['secret']})
            response = conn.getresponse()
            result = json.loads(response.read(16384))
            if response.status != 200:
                raise ValueError(result.get('error', 'Worker rejected this action.'))
            expected_identity = (APP, revision(), c['state_id'])
            if (result.get('app'), result.get('revision'), result.get('state_id')) != expected_identity:
                raise ValueError('Incompatible app/version/state owns this port. Let work finish and use its original launcher.')
            if any(result.get(k) != record.get(k) for k in ('pid', 'birth', 'instance', 'revision', 'state_id')):
                raise ValueError('Worker record conflicts with the responding process. No process was stopped.')
            return result
        finally:
            conn.close()

    def status(self):
        self.initialize()
        record = self.state / 'worker.json'
        if not record.exists():
            return {'running': False, 'active': 0, 'live': False}
        try:
            return self.control('status')
        except ConnectionRefusedError:
            value = json.loads(record.read_text('utf-8'))
            birth = process_birth(value['pid'])
            if birth is not None and (not value.get('birth') or birth == value['birth']):
                raise ValueError('Recorded PID is still present or reused, but verified worker control is unavailable. Nothing was stopped.')
            return {'running': False, 'active': 0, 'live': False}

    def start(self, role='red', live=False):
        self.initialize()
        if role not in ('red', 'blue', 'harness'):
            raise ValueError('Choose a local role.')
        with lease(self.state / 'launcher.lock'):
            current = self.status()
            if current['running']:
                if current['live'] != bool(live):
                    raise ValueError('Mode differs from the running worker. Stop it when idle before changing SAFE/live mode.')
                self.config['role'] = role
                save(self.state / 'app.json', self.config)
                self._recognized_config = (self.state / 'app.json').read_bytes()
                return current
            import station_ops
            station_ops.free_port(self.config['port'])
            if not self.certificate_ready():
                raise ValueError('Approve local HTTPS setup first.')
            self.config.update(role=role, live=bool(live))
            save(self.state / 'app.json', self.config)
            self._recognized_config = (self.state / 'app.json').read_bytes()
            options = ({'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                       if os.name == 'nt' else {'start_new_session': True})
            worker_record = self.state / 'worker.json'
            previous_record = worker_record.read_bytes() if worker_record.exists() else None
            with (self.state / 'worker-errors.log').open('ab') as log:
                command = worker_command(self.state)
                if self.fixture:
                    command += ['--fixture', str(self.fixture)]
                child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **options)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise ValueError('Worker startup failed. View errors for the private failure code; no automatic retry.')
                try:
                    # A stopped worker's identity remains on disk until its successor publishes.
                    if worker_record.read_bytes() != previous_record:
                        result = self.control('status')
                        if result['pid'] == child.pid:
                            return result
                        raise ValueError('A different worker answered during startup. Nothing was stopped.')
                except (ConnectionRefusedError, FileNotFoundError):
                    pass
                time.sleep(.1)
            raise ValueError('Startup timed out. Refresh status before retrying; a worker may still be starting.')

    def stop(self):
        self.initialize()
        with lease(self.state / 'launcher.lock'):
            current = self.status()
            if not current['running']:
                return current
            self.control('stop', instance=current['instance'])
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                if process_birth(current['pid']) is None:
                    return {'running': False, 'active': 0, 'live': current['live']}
                time.sleep(.1)
            raise ValueError('Idle shutdown was accepted but process exit is not yet proved. Refresh status; no forced termination.')

    def open_workspace(self, role):
        self.initialize()
        return self.control('open', role=role)['url']

    def retain_error(self, exc):
        # Do not serialize arbitrary exceptions, which can contain content or secrets.
        code = type(exc).__name__
        try:
            # Failed setup must not adopt or write into an unrecognized folder.
            if self._recognized_config is None:
                return code
            safe_path(self.state)
            config = self.state / 'app.json'
            history = self.state / 'launcher-errors.log'
            if config.is_symlink() or history.is_symlink() or config.read_bytes() != self._recognized_config:
                return code
            with history.open('a', encoding='utf-8') as log:
                log.write(time.strftime('%Y-%m-%dT%H:%M:%S') + ' ' + code + '\n')
        except (OSError, ValueError):
            # Retention failure must not hide the original actionable GUI error.
            pass
        return code

    def export_diagnostics(self, target):
        self.initialize()
        result = {'schema': 'arcade-desktop-diagnostics/1', 'app': APP, 'revision': revision(),
                  'platform': sys.platform, 'certificate_complete': self.certificate_ready()}
        try:
            status = self.status()
            result.update({k: status[k] for k in ('running', 'active', 'live')})
        except Exception as exc:
            result['error_code'] = type(exc).__name__
        # No state path, identifiers, tokens, logs, prompts or personal keys.
        save(Path(target), result)
