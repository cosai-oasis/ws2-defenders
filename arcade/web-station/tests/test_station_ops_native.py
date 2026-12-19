"""Real Windows hidden processes on temporary synthetic state, without model calls."""
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cloud_members
import cloud_runs
import cloud_workspace
import station_ops as ops


class PreflightTests(unittest.TestCase):
    def test_slow_start_requires_identity_and_reachable_port(self):
        record = dict(python=str(Path(sys.executable).resolve()), pid=1, port=8765,
                      origin='https://station.example.test', stdout='out', stderr='err')
        with patch.object(ops, 'read_record', return_value=(Path('session'), record)), \
             patch.object(ops, 'owned', side_effect=[False, True]) as owned, \
             patch.object(ops.socket, 'create_connection') as connect, \
             patch.object(ops, 'time') as clock, contextlib.redirect_stdout(io.StringIO()) as out:
            clock.monotonic.side_effect = [0, 1, 20 if os.name == 'nt' else 10]
            ops.main(['wait', '--session', 'session'])
            self.assertEqual(owned.call_count, 2)
            connect.assert_called_once_with(('127.0.0.1', record['port']), timeout=.25)
            self.assertIn('Running', out.getvalue())

    def test_start_deadline_still_refuses_unreachable_port(self):
        record = dict(python=str(Path(sys.executable).resolve()), pid=1, port=8765, stderr='err')
        with patch.object(ops, 'read_record', return_value=(Path('session'), record)), \
             patch.object(ops, 'owned', return_value=True), \
             patch.object(ops.socket, 'create_connection', side_effect=OSError()), \
             patch.object(ops, 'time') as clock, contextlib.redirect_stderr(io.StringIO()) as error:
            clock.monotonic.side_effect = [0, 1, 46]
            with self.assertRaises(SystemExit) as stopped:
                ops.main(['wait', '--session', 'session'])
            self.assertEqual(stopped.exception.code, 1)
            self.assertIn('Startup not confirmed', error.getvalue())

    def fixture(self, root):
        cloud_members.Members(root / 'members.sqlite3')
        cloud_runs.Runs(root / 'runs').close()
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        return dict(members=str(root / 'members.sqlite3'), store=str(root / 'runs'),
                    origin='https://station.example.test', port=port, proxy=True, max_rounds=1)

    def test_read_only_preflight_and_tls_failure_retain_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            record = self.fixture(root)
            before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
            ops.preflight(record)
            record.update(tls_cert=str(root / 'missing.pem'), tls_key=str(root / 'missing.key'))
            with self.assertRaisesRegex(ValueError, 'existing regular file'):
                ops.preflight(record)
            self.assertEqual(before, {p: p.read_bytes() for p in root.rglob('*') if p.is_file()})

    def test_active_and_missing_store_refused_without_initialization(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            record = self.fixture(root)
            with ops.database(root / 'runs' / 'runs.sqlite3') as db:
                self.assertEqual(db.execute('SELECT count(*) FROM runs').fetchone()[0], 0)
            import sqlite3
            with contextlib.closing(sqlite3.connect(root / 'runs' / 'runs.sqlite3')) as db:
                db.execute("INSERT INTO runs VALUES ('r','red','t','f','running','{}')")
                db.commit()
            with self.assertRaisesRegex(ValueError, 'active/interrupted'):
                ops.preflight(record)
            record['store'] = str(root / 'missing')
            with self.assertRaisesRegex(ValueError, 'existing regular file'):
                ops.preflight(record)
            self.assertFalse((root / 'missing').exists())

    def test_prepare_reuses_executable_and_run_is_single_use(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            record = self.fixture(root)
            session = root / 'launch.json'
            arguments = ['prepare', '--session', str(session), '--stdout', str(root / 'out.log'),
                         '--stderr', str(root / 'err.log'), '--proxy', '--live']
            for key in ('members', 'store', 'origin', 'port', 'max_rounds'):
                arguments.extend(['--' + key.replace('_', '-'), str(record[key])])
            with contextlib.redirect_stdout(io.StringIO()):
                ops.main(arguments)
            saved = json.loads(session.read_text())
            self.assertEqual(saved['python'], str(Path(sys.executable).resolve()))
            self.assertTrue(saved['live'])
            # An identity-access failure must retain its receipt and prevent a blind second run.
            with patch.object(ops, 'process_identity', side_effect=ValueError('CIM access denied')):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    ops.main(['run', '--session', str(session), '--token', saved['token']])
            self.assertTrue(session.with_name(session.name + '.started').is_file())
            with contextlib.redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit):
                ops.main(['run', '--session', str(session), '--token', saved['token']])
            self.assertIn('already attempted', error.getvalue())

    def test_existing_store_lock_and_invalid_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cloud_members.Members(root / 'members.sqlite3')
            store = cloud_runs.Runs(root / 'runs')
            record = dict(members=str(root / 'members.sqlite3'), store=str(root / 'runs'),
                          origin='https://localhost', port=8446, proxy=True, max_rounds=1)
            try:
                with self.assertRaisesRegex(ValueError, 'owns'):
                    ops.preflight(record)
            finally:
                store.close()
            record['origin'] = 'http://localhost'
            with self.assertRaisesRegex(ValueError, 'HTTPS origin'):
                ops.preflight(record)
            self.assertTrue((root / 'runs' / 'worker.lock').exists())

    def test_run_rejects_unownable_identity_before_saving_pid_or_starting_server(self):
        for mismatch in ('source', 'executable', 'token'):
            if mismatch == 'executable' and os.name != 'nt':
                continue
            with self.subTest(mismatch=mismatch), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                record = self.fixture(root)
                session = root / 'launch.json'
                arguments = ['prepare', '--session', str(session), '--stdout', str(root / 'out.log'),
                             '--stderr', str(root / 'err.log'), '--proxy']
                for key in ('members', 'store', 'origin', 'port', 'max_rounds'):
                    arguments.extend(['--' + key.replace('_', '-'), str(record[key])])
                with contextlib.redirect_stdout(io.StringIO()):
                    ops.main(arguments)
                saved = json.loads(session.read_text())
                source = str(ops.SOURCE).swapcase() if mismatch == 'source' else str(ops.SOURCE)
                token = 'unrelated-token' if mismatch == 'token' else saved['token']
                identity = {'command': f'{source} run --token {token}',
                            'executable': 'unrelated-python.exe' if mismatch == 'executable' else saved['python'],
                            'metadata': saved['token']}
                with patch.object(ops, 'process_identity', return_value=identity), \
                        patch.object(cloud_workspace, 'main') as server, \
                        contextlib.redirect_stderr(io.StringIO()) as error:
                    with self.assertRaises(SystemExit):
                        ops.main(['run', '--session', str(session), '--token', saved['token']])
                self.assertIn('launch identity', error.getvalue())
                server.assert_not_called()
                self.assertNotIn('pid', json.loads(session.read_text()))
                self.assertTrue(session.with_name(session.name + '.started').is_file())

    def test_source_cli_wrong_case(self):
        with contextlib.redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit):
                cloud_workspace.main(['--Live'])
        self.assertIn('lowercase --live', error.getvalue())


@unittest.skipUnless(os.name == 'nt', 'native Windows PowerShell journey')
class PowerShellJourney(unittest.TestCase):
    def invoke(self, *arguments, success=True):
        shell = str(Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe')
        env = os.environ.copy()
        env['ARCADE_PYTHON'] = sys.executable
        if not hasattr(self, '_capture_dir'):
            self._capture_dir = tempfile.TemporaryDirectory(prefix='arcade-operator-output-')
            self.addCleanup(self._capture_dir.cleanup)
        # Hidden children can retain pipe handles; files let the launcher exit independently.
        with tempfile.NamedTemporaryFile(dir=self._capture_dir.name, delete=False) as out, \
                tempfile.NamedTemporaryFile(dir=self._capture_dir.name, delete=False) as err:
            result = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-File', str(ops.SOURCE.with_name('station.ps1')), *arguments],
                                    env=env, stdout=out, stderr=err, timeout=90)
        result.stdout = Path(out.name).read_text(encoding='utf-8', errors='replace')
        result.stderr = Path(err.name).read_text(encoding='utf-8', errors='replace')
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result.stdout + result.stderr

    def test_fresh_safe_and_synthetic_live_sessions(self):
        # Existing approved proxy mode exercises loopback only. Native TLS cert preflight is checked separately.
        with tempfile.TemporaryDirectory(prefix='ARCADE synthetic space ') as folder:
            root = Path(folder)
            cloud_members.Members(root / 'members.sqlite3').issue('red', 'Synthetic', ['red'])
            cloud_runs.Runs(root / 'runs').close()
            for mode in ('safe', 'live'):
                with self.subTest(mode=mode):
                    with socket.socket() as probe:
                        probe.bind(('127.0.0.1', 0))
                        port = probe.getsockname()[1]
                    session = root / (mode + '.json')
                    args = ['start', '--members', str(root / 'members.sqlite3'), '--store', str(root / 'runs'),
                            '--origin', 'https://station.example.test', '--proxy', '--port', str(port), '--max-rounds', '1',
                            '--session', str(session), '--stdout', str(root / (mode + '.stdout.log')),
                            '--stderr', str(root / (mode + '.stderr.log'))]
                    if mode == 'live':
                        args += ['--live']
                    try:
                        output = self.invoke(*args)
                        self.assertIn('Running', output)
                        self.assertIn('Running', self.invoke('status', '--session', str(session)))
                        self.assertEqual(json.loads(session.read_text())['live'], mode == 'live')
                        self.assertIn('Stopped', self.invoke('stop', '--session', str(session)))
                        self.assertIn('Stopped', self.invoke('status', '--session', str(session)))
                        self.assertIn('Preflight failed', self.invoke(*args, success=False))
                    finally:
                        if session.exists():
                            _, record = ops.read_record(session)
                            if record.get('pid') and ops.owned(record):
                                ops.stop(record, 0)
            self.assertIn('lowercase --live', self.invoke('start', '--Live', success=False))


if __name__ == '__main__':
    unittest.main()
