import unittest
import gc
from contextlib import contextmanager, closing
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
from unittest.mock import patch

from desktop_backend import Backend, APP, process_birth, save


def make_fixture(folder):
    openssl = shutil.which('openssl')
    if not openssl:
        candidate = Path('C:/Program Files/Git/usr/bin/openssl.exe')
        if candidate.is_file():
            openssl = str(candidate)
    if not openssl:
        raise RuntimeError('Offline certificate fixture requires the existing OpenSSL executable; no trust modification.')
    folder.mkdir()
    config = folder / 'fixture.cnf'
    config.write_text('[req]\ndistinguished_name=dn\n[dn]\n', encoding='ascii')
    subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-sha256', '-days', '2',
                    '-config', str(config),
                    '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost',
                    '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'extendedKeyUsage=serverAuth',
                    '-addext', 'keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign',
                    '-addext', 'subjectKeyIdentifier=hash',
                    '-keyout', str(folder / 'localhost-key.pem'), '-out', str(folder / 'localhost.pem')],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    shutil.copyfile(folder / 'localhost.pem', folder / 'arcade-local-ca.pem')
    subprocess.run([openssl, 'verify', '-purpose', 'sslserver', '-CAfile', str(folder / 'arcade-local-ca.pem'),
                    str(folder / 'localhost.pem')], capture_output=True, check=True)
    return folder


def cleanup_fixture(directory):
    # Windows can report process exit before its inherited log handles are released.
    deadline = time.monotonic() + 3
    while True:
        try:
            directory.cleanup()
            return
        except PermissionError as error:
            if getattr(error, 'winerror', None) != 32 or time.monotonic() >= deadline:
                raise
            time.sleep(.05)


@contextmanager
def synthetic_backend():
    directory = tempfile.TemporaryDirectory(prefix='arcade-desktop-test-')
    try:
        temporary = directory.name
        root = Path(temporary).resolve()
        fixture = make_fixture(root / 'fixture')
        backend = Backend(root / 'app', fixture)
        backend.initialize()
        backend.provision()
        try:
            yield backend
        finally:
            if (backend.state / 'worker.json').exists():
                backend.stop()
    finally:
        cleanup_fixture(directory)


def get(backend, path, cookie=''):
    conn = http.client.HTTPSConnection('localhost', backend.config['port'], timeout=5,
                                     context=ssl.create_default_context(cafile=str(backend.state / 'arcade-local-ca.pem')))
    try:
        conn.request('GET', path, headers={'Cookie': cookie})
        response = conn.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        conn.close()


class CleanupTests(unittest.TestCase):
    def test_only_transient_windows_sharing_violations_retry(self):
        from unittest.mock import Mock
        busy = PermissionError('fixture log busy')
        busy.winerror = 32
        directory = Mock()
        directory.cleanup.side_effect = [busy, None]
        with patch.object(time, 'sleep'):
            cleanup_fixture(directory)
        self.assertEqual(directory.cleanup.call_count, 2)
        directory.cleanup.side_effect = PermissionError('permission denied')
        with self.assertRaises(PermissionError):
            cleanup_fixture(directory)

    def test_permanent_lock_fails(self):
        from unittest.mock import Mock
        busy = PermissionError('fixture log busy')
        busy.winerror = 32
        directory = Mock()
        directory.cleanup.side_effect = busy
        with patch.object(time, 'monotonic', side_effect=[0, 4]):
            with self.assertRaises(PermissionError):
                cleanup_fixture(directory)


class ContractTests(unittest.TestCase):
    def test_unreachable_worker_recovers_only_when_recorded_identity_is_gone(self):
        with tempfile.TemporaryDirectory(prefix='arcade-pid-reuse-') as temporary:
            backend = Backend(Path(temporary).resolve() / 'app')
            backend.initialize()
            pid = os.getpid()
            birth = process_birth(pid)
            self.assertIsNotNone(birth)
            record = backend.state / 'worker.json'
            with patch.object(backend, 'control', side_effect=ConnectionRefusedError):
                save(record, {'pid': pid, 'birth': str(birth) + '-old-worker'})
                self.assertFalse(backend.status()['running'])
                self.assertEqual(process_birth(pid), birth)
                save(record, {'pid': pid, 'birth': birth})
                with self.assertRaisesRegex(ValueError, 'verified worker control is unavailable'):
                    backend.status()
                # Missing birth is not evidence that the recorded worker is gone.
                save(record, {'pid': pid})
                with self.assertRaisesRegex(ValueError, 'verified worker control is unavailable'):
                    backend.status()
                self.assertEqual(process_birth(pid), birth)

    def test_worker_startup_failure_retains_sanitized_code(self):
        from desktop_backend import worker_command
        with tempfile.TemporaryDirectory(prefix='arcade-worker-error-') as temporary:
            backend = Backend(Path(temporary).resolve() / 'app')
            backend.initialize()
            # No certificates: a real worker must fail without provisioning trust.
            result = subprocess.run(worker_command(backend.state), capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 1)
            history = (backend.state / 'launcher-errors.log').read_text()
            self.assertIn('ValueError', history)
            self.assertNotIn(backend.config['secret'], history)
            self.assertFalse((backend.state / 'worker.json').exists())

    def test_frozen_command_needs_no_system_python(self):
        from desktop_backend import worker_command
        self.assertEqual(worker_command('state', frozen=True, executable='Arcade.exe'),
                         ['Arcade.exe', '--worker', '--state', 'state'])

    def test_tls_partial_preserved_and_fixture_requires_explicit_configuration(self):
        with tempfile.TemporaryDirectory() as root:
            b = Backend(Path(root).resolve() / 'app')
            b.initialize()
            cert = b.state / 'localhost.pem'
            cert.write_bytes(b'partial-certificate')
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                b.provision()
            self.assertEqual(cert.read_bytes(), b'partial-certificate')
            with self.assertRaisesRegex(ValueError, 'identity/configuration'):
                Backend(b.state, Path(root).resolve() / 'fixture').initialize()

    def test_unknown_state_and_original_stores_preserved(self):
        with tempfile.TemporaryDirectory() as root:
            original = Path(root).resolve() / '.arcade-local-pilot'
            original.mkdir()
            sentinel = original / 'members.sqlite3'
            sentinel.write_bytes(b'original-store')
            with self.assertRaisesRegex(ValueError, 'unrecognized'):
                Backend(original).initialize()
            new = Backend(Path(root).resolve() / 'new-app')
            first = new.initialize().copy()
            self.assertEqual(Backend(new.state).initialize(), first)
            self.assertNotIn(first['port'], (8446, 8447))
            self.assertEqual(sentinel.read_bytes(), b'original-store')
            # An empty directory left by failed ACL setup is not implicitly private.
            empty = Path(root).resolve() / 'failed-permissions-setup'
            empty.mkdir()
            with self.assertRaisesRegex(ValueError, 'unrecognized'):
                Backend(empty).initialize()
            self.assertEqual(list(empty.iterdir()), [])

    def test_error_and_diagnostics_are_allowlisted(self):
        with tempfile.TemporaryDirectory() as root:
            b = Backend(Path(root).resolve() / 'app')
            b.initialize()
            b.retain_error(ValueError('secret-token private prompt'))
            b.export_diagnostics(Path(root).resolve() / 'diagnostics.json')
            export = (Path(root).resolve() / 'diagnostics.json').read_text()
            self.assertNotIn(b.config['secret'], export)
            self.assertNotIn(str(b.state), export)
            self.assertNotIn('secret-token', (b.state / 'launcher-errors.log').read_text())
            self.assertEqual(json.loads(export)['schema'], 'arcade-desktop-diagnostics/1')

    def test_active_admission_and_schedule_refuse_idle_stop(self):
        import cloud_members, cloud_runs, cloud_workspace
        from desktop_worker import idle_shutdown
        with tempfile.TemporaryDirectory() as root:
            runs = cloud_runs.Runs(Path(root).resolve() / 'runs')
            app = cloud_workspace.Workspace(runs, {}, 'https://localhost:12345')
            try:
                runs._active.add('red')
                with self.assertRaisesRegex(ValueError, 'active'):
                    idle_shutdown(app)
                self.assertFalse(runs.closing.is_set())
                runs._active.clear()
                runs._scheduled.add('schedule')
                with self.assertRaisesRegex(ValueError, 'active'):
                    idle_shutdown(app)
                runs._scheduled.clear()
                idle_shutdown(app)
                self.assertTrue(runs.closing.is_set())
            finally:
                runs._active.clear()
                runs._scheduled.clear()
                runs.close()

    def test_occupied_port_never_reused_or_killed(self):
        with synthetic_backend() as b, socket.socket() as listener:
            listener.bind(('127.0.0.1', b.config['port']))
            listener.listen()
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                b.start()
            self.assertEqual(listener.getsockname()[1], b.config['port'])

    def test_real_background_relaunch_internal_bootstrap_and_safe_stop(self):
        with synthetic_backend() as b:
            status = b.start('red')
            self.assertTrue(status['running'])
            self.assertFalse(status['live'])
            fresh = Backend(b.state, b.fixture)
            fresh.initialize()
            self.assertEqual(fresh.start('blue')['pid'], status['pid'])
            url = fresh.open_workspace('blue')
            path = url.removeprefix(b.config['origin'])
            code, _, headers = get(b, path)
            self.assertEqual(code, 303)
            self.assertIn('HttpOnly', headers['Set-Cookie'])
            self.assertEqual(get(b, path)[0], 403)  # one-use handoff
            cookie = headers['Set-Cookie'].split(';')[0]
            code, body, _ = get(b, '/api/me', cookie)
            # Existing API exposes native membership through /api/session.
            code, body, _ = get(b, '/', cookie)
            self.assertEqual(code, 200)
            self.assertIn(b'html', body.lower())
            self.assertFalse(fresh.stop()['running'])
            self.assertIsNone(process_birth(status['pid']))
            self.assertFalse(fresh.status()['running'])
            reopened = Backend(b.state, b.fixture)
            restarted = reopened.start('blue')
            self.assertNotEqual(restarted['instance'], status['instance'])
            self.assertEqual(reopened.status()['instance'], restarted['instance'])
            handoff = reopened.open_workspace('blue').removeprefix(b.config['origin'])
            self.assertEqual(get(reopened, handoff)[0], 303)

    def test_identity_conflicts_and_active_database_refuse_stop(self):
        import sqlite3
        with synthetic_backend() as b:
            status = b.start()
            record_path = b.state / 'worker.json'
            record = json.loads(record_path.read_text())
            changed = dict(record, pid=os.getpid())
            save(record_path, changed)
            try:
                with self.assertRaises(ValueError):
                    b.stop()
                self.assertIsNotNone(process_birth(status['pid']))
            finally:
                save(record_path, record)
            with closing(sqlite3.connect(b.state / 'runs/runs.sqlite3')) as db, db:
                db.execute("INSERT INTO runs VALUES ('synthetic-active','red','token','fingerprint','running','{}')")
            try:
                with self.assertRaisesRegex(ValueError, 'refused'):
                    b.stop()
                self.assertTrue(b.status()['running'])
            finally:
                with closing(sqlite3.connect(b.state / 'runs/runs.sqlite3')) as db, db:
                    db.execute("DELETE FROM runs WHERE id='synthetic-active'")
            self.assertFalse(b.stop()['running'])


class GuiTests(unittest.TestCase):
    def tearDown(self):
        # Collect destroyed Tk cycles on their owning thread before a later
        # backend thread can trigger Python's cyclic collector.
        gc.collect()

    def test_actual_tk_known_state_launch_failure_retains_error(self):
        import tkinter as tk
        from launcher import Launcher

        class Dialogs:
            @staticmethod
            def showerror(*args, **kwargs):
                pass

        with synthetic_backend() as backend:
            root = tk.Tk()
            ui = Launcher(root, backend, dialogs=Dialogs)
            def settle():
                deadline = time.monotonic() + 10
                while ui.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertFalse(ui.busy)
            try:
                settle()
                ui.role.set('blue')
                with patch('desktop_backend.subprocess.Popen', side_effect=OSError('synthetic secret launch detail')):
                    ui.buttons['open'].invoke()
                    settle()
                self.assertTrue(root.winfo_viewable())
                self.assertIn('OSError', ui.last_error)
                history = (backend.state / 'launcher-errors.log').read_text()
                self.assertIn('OSError', history)
                self.assertNotIn('synthetic secret', history)
                # The same recognized state shows the retained code after relaunch.
                ui.destroy()
                root = tk.Tk()
                messages = []
                Dialogs.showinfo = lambda *args, **kwargs: messages.append(args)
                ui = Launcher(root, Backend(backend.state, backend.fixture), dialogs=Dialogs)
                settle()
                ui.buttons['errors'].invoke()
                self.assertIn('OSError', messages[0][1])
            finally:
                ui.destroy()

    def test_actual_tk_refused_state_has_no_error_log_writes(self):
        import tkinter as tk
        from launcher import Launcher

        class Dialogs:
            errors = []

            @staticmethod
            def showerror(*args, **kwargs):
                Dialogs.errors.append(args)

        with tempfile.TemporaryDirectory(prefix='arcade-desktop-refused-') as temporary:
            for contents in ({}, {'original.txt': b'preserve me'}, {'app.json': b'{}'}):
                with self.subTest(contents=contents):
                    state = Path(temporary).resolve() / str(len(Dialogs.errors))
                    state.mkdir()
                    for name, data in contents.items():
                        (state / name).write_bytes(data)
                    root = tk.Tk()
                    ui = Launcher(root, Backend(state), dialogs=Dialogs)
                    try:
                        deadline = time.monotonic() + 10
                        while ui.busy and time.monotonic() < deadline:
                            root.update()
                            time.sleep(.01)
                        root.update()
                        self.assertFalse(ui.busy)
                        self.assertTrue(root.winfo_viewable())
                        self.assertIn('ValueError', ui.last_error)
                        self.assertTrue(Dialogs.errors)
                        self.assertEqual({p.name: p.read_bytes() for p in state.iterdir()}, contents)
                    finally:
                        ui.destroy()

    def test_actual_tk_responsive_open_relaunch_and_idle_close(self):
        import tkinter as tk
        from launcher import Launcher
        class Dialogs:
            @staticmethod
            def askyesno(*args, **kwargs): return True
            @staticmethod
            def askyesnocancel(*args, **kwargs): return True
            @staticmethod
            def showerror(*args, **kwargs): raise AssertionError(args)
        with synthetic_backend() as b:
            opened = []
            root = tk.Tk()
            ui = Launcher(root, b, opened.append, Dialogs)
            ticks = []
            def tick():
                ticks.append(time.monotonic())
                if root.winfo_exists(): root.after(10, tick)
            root.after(10, tick)
            def settle():
                deadline = time.monotonic() + 30
                while ui.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertFalse(ui.busy)
                root.update()
            try:
                settle()
                ui.buttons['open'].invoke()
                settle()
                first = b.status()['pid']
                self.assertEqual(len(opened), 1)
                self.assertGreater(len(ticks), 5)
                self.assertIn('Running', ui.status.get())
                ui.buttons['open'].invoke()
                settle()
                self.assertEqual(b.status()['pid'], first)
                self.assertTrue(root.winfo_viewable())
            finally:
                ui.destroy()
            root2 = tk.Tk()
            ui = Launcher(root2, Backend(b.state, b.fixture), opened.append, Dialogs)
            root = root2
            try:
                settle()
                self.assertIn('Running', ui.status.get())
                ui.buttons['stop'].invoke()
                settle()
                self.assertIn('Stopped', ui.status.get())
            finally:
                ui.destroy()


if __name__ == '__main__':
    unittest.main()
