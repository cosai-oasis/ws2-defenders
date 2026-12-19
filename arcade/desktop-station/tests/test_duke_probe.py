import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import duke_client
import launcher


class FrozenProbeTests(unittest.TestCase):
    def test_explicit_probe_records_success_and_failure_without_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'probe.json'
            for passed in (True, False):
                with self.subTest(passed=passed), \
                     patch.object(sys, 'argv', ['launcher', '--check-duke-tls', str(output)]), \
                     patch.object(duke_client, 'probe', return_value='HTTP 401',
                                  side_effect=None if passed else duke_client.CheckError('TLS rejected')), \
                     patch.object(launcher, 'Backend', side_effect=AssertionError('No workspace permitted')):
                    with self.assertRaises(SystemExit) as exit:
                        launcher.main()
                    self.assertEqual(exit.exception.code, 0 if passed else 1)
                    record = json.loads(output.read_text())
                    self.assertEqual(record['pass'], passed)
                    self.assertIsInstance(record['elapsed_ms'], int)
                    self.assertGreaterEqual(record['elapsed_ms'], 0)
                    self.assertIn('phase', record)
                    self.assertNotIn('Authorization', output.read_text())
                    self.assertNotIn('Traceback', output.read_text())
