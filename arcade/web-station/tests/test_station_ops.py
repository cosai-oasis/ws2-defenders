"""Operator helpers use disposable existing state; never a real provider."""
import contextlib
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch


class OperatorTests(unittest.TestCase):
    def test_helper_exists_and_rejects_wrong_case(self):
        import station_ops as ops
        with contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                ops.main(['prepare', '--Live'])
        self.assertIn('lowercase --live', err.getvalue())

    def test_missing_state_never_created(self):
        import station_ops as ops
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / 'missing'
            with self.assertRaisesRegex(ValueError, 'existing'):
                ops.existing_file(missing)
            self.assertFalse(missing.exists())

    def test_python_minimum(self):
        import station_ops as ops
        with self.assertRaisesRegex(ValueError, '3.12'):
            ops.compatible((3, 11))
        ops.compatible((3, 12))

    def test_occupied_port(self):
        import station_ops as ops
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            with self.assertRaisesRegex(ValueError, 'port'):
                ops.free_port(listener.getsockname()[1])

    def test_stop_refuses_reused_pid(self):
        import station_ops as ops
        record = {'pid': 99, 'identity': {'birth': 'old'}}
        with patch.object(ops, 'process_identity', return_value={'birth': 'new'}):
            with self.assertRaisesRegex(ValueError, 'identity'):
                ops.owned(record)

    def test_identity_requires_source_executable_and_launch_token(self):
        import station_ops as ops
        record = {'pid': 99, 'python': '/python', 'token': 'owned-token',
                  'identity': {'birth': 'same', 'executable': '/python', 'command': 'unrelated.py'}}
        with patch.object(ops, 'process_identity', return_value=record['identity']):
            with self.assertRaisesRegex(ValueError, 'launch identity'):
                ops.owned(record)

    def test_identity_query_failure_is_actionable(self):
        import station_ops as ops
        import subprocess
        from pathlib import PureWindowsPath
        failure = subprocess.CompletedProcess([], 1, '', 'Get-CimInstance : Access denied (0x80041003)')
        with patch.object(ops.os, 'name', 'nt'), patch.dict(ops.os.environ, {'SystemRoot': 'C:/Windows'}), \
                patch.object(ops, 'Path', PureWindowsPath), patch.object(ops.subprocess, 'run', return_value=failure):
            with self.assertRaisesRegex(ValueError, 'Access denied'):
                ops.process_identity(99)

    def test_stop_waits_without_signalling_active_work(self):
        import station_ops as ops
        record = {'store': 'unused', 'pid': 99, 'identity': {}}
        with patch.object(ops, 'owned'), patch.object(ops, 'active_work', return_value=1), patch.object(ops.os, 'kill') as kill:
            with self.assertRaisesRegex(ValueError, 'active'):
                ops.stop(record, 0)
            kill.assert_not_called()
