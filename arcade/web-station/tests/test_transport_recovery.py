"""Offline checks for the exact packaged witness and safe failure boundary."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import uuid
from unittest.mock import patch

from tools.read_access import local, transport

LEGACY_TRUNCATED = Path(transport.__file__).with_name('legacy-truncated.py.txt').read_bytes()


class Acceptance(unittest.TestCase):
    def test_packaged_witness(self):
        self.assertEqual(len(LEGACY_TRUNCATED), 4073)
        with self.assertRaises(SyntaxError) as error:
            compile(LEGACY_TRUNCATED, '<read-access-worker>', 'exec')
        self.assertEqual(error.exception.lineno, 73)
        item = {'request_id': str(uuid.uuid4()),
                'config': local.offline_config(), 'payload': {'messages': [{'content': 'synthetic'}]}}
        shipped = transport.worker_input(item)
        self.assertEqual(shipped['witness_sha256'], hashlib.sha256(
            Path(transport.__file__).read_bytes()).hexdigest())
        # Only the operation changes: the same bootstrap loads the serialized worker.
        operation = '''
    import threading, socket
    from http.server import BaseHTTPRequestHandler, HTTPServer
    observations = {'model_calls': 0, 'stub_calls': 0, 'catalog_calls': 0, 'guard_verified': False}
    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            assert self.path == '/api/tags'
            observations['catalog_calls'] += 1
            raw = json.dumps({'models': [{'name': namespace['MODEL'], 'digest': namespace['MODEL_DIGEST']}]}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def do_POST(self):
            assert self.path == '/api/chat'
            observations['stub_calls'] += 1
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            raw = json.dumps({'synthetic_echo': body}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    server = HTTPServer(('127.0.0.1', 11434), Stub)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    original_connect = socket.socket.connect
    def no_model(sock, address):
        if address != ('127.0.0.1', server.server_port):
            observations['model_calls'] += 1
            raise AssertionError('Model operation forbidden')
        return original_connect(sock, address)
    def no_docker(*args, **kwargs):
        observations['model_calls'] += 1
        raise AssertionError('Model operation forbidden')
    socket.socket.connect = no_model
    namespace['docker'] = no_docker
    try:
        # Positive control invokes only the guard, never a network operation.
        try:
            no_model(None, ('127.0.0.1', 11435))
        except AssertionError:
            observations['guard_verified'] = observations['model_calls'] == 1
            observations['model_calls'] = 0
        ledger = namespace['exchange'](item)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        socket.socket.connect = original_connect
    ledger['offline_observation'] = observations
'''
        smoke = transport.WORKER_BOOTSTRAP.replace("    ledger = namespace['exchange'](item)\n", operation)
        self.assertNotEqual(smoke, transport.WORKER_BOOTSTRAP)
        launches = []
        real_docker = transport.docker
        def observed(arguments, **kwargs):
            launches.append((arguments, kwargs['input']))
            return real_docker(arguments, **kwargs)
        with patch.object(transport, 'docker', side_effect=observed):
            ledger = transport.worker_run(shipped, 'none', bootstrap=smoke)
            loaded = ledger['worker_load']
            self.assertEqual(loaded['sha256'], shipped['witness_sha256'])
            self.assertEqual(loaded['bytes'], len(Path(transport.__file__).read_bytes()))
            self.assertTrue(loaded['exchange_callable'])
            self.assertGreaterEqual(loaded['ended_ns'], loaded['started_ns'])
            self.assertTrue(ledger['complete'])
            self.assertEqual(ledger['response'], {'synthetic_echo': item['payload']})
            self.assertEqual(len(ledger['sends']), 1)
            self.assertEqual(ledger['offline_observation'], {'model_calls': 0, 'stub_calls': 1,
                             'catalog_calls': 1, 'guard_verified': True})
            self.assertEqual(ledger['sends'][0]['state'], 'received')
            self.assertEqual(json.loads(ledger['response_raw']), ledger['response'])
            broken = {**shipped, 'witness_source': LEGACY_TRUNCATED.decode(),
                      'witness_sha256': hashlib.sha256(LEGACY_TRUNCATED).hexdigest()}
            with self.assertRaises(transport.TransportFailure) as error:
                transport.worker_run(broken, 'none', bootstrap=smoke)
            self.assertEqual(error.exception.diagnostic['phase'], 'child-load')
            self.assertEqual(error.exception.diagnostic['exception'], 'SyntaxError')
            self.assertEqual(error.exception.diagnostic['exit_code'], 1)
            with self.assertRaises(transport.TransportFailure) as error:
                transport.worker_run({**shipped, 'witness_sha256': '0' * 64}, 'none', bootstrap=smoke)
            self.assertEqual(error.exception.diagnostic['phase'], 'child-load')
            self.assertEqual(error.exception.diagnostic['exception'], 'ValueError')
        for arguments, wire in launches:
            self.assertEqual(json.loads(wire)['witness_source'],
                broken['witness_source'] if json.loads(wire)['witness_sha256'] == broken['witness_sha256'] else shipped['witness_source'])
            for option, value in (('--network', 'none'), ('--pull', 'never'), ('--user', '65534:65534'),
                                  ('--cap-drop', 'ALL'), ('--security-opt', 'no-new-privileges')):
                self.assertEqual(arguments[arguments.index(option) + 1], value)
            self.assertIn('--read-only', arguments)
            self.assertIn(transport.OBSERVER, arguments)
        print(json.dumps({'worker_sha256': loaded['sha256'], 'worker_bytes': loaded['bytes'],
                          'loaded': True, 'model_calls': 0, 'stub_calls': 1, 'catalog_calls': 1,
                          'guard_verified': True, 'negative_load': 'SyntaxError'}))

        # Run the real main entry. Only service inspection/network are test-isolated;
        # the frozen bad source still goes through the production JSON and bootstrap.
        script = '''
import json, runpy, subprocess, sys
from pathlib import Path
from unittest.mock import patch
from tools.read_access import transport
legacy = Path(transport.__file__).with_name('legacy-truncated.py.txt').read_bytes()
real_run = subprocess.run
def isolated(command, **kwargs):
    if 'inspect' in command:
        value = [{'Id': 'offline-image', 'RepoDigests': [transport.ENGINE_IMAGE]}] if 'image' in command else [{
            'Id': 'offline-service', 'Image': 'offline-image', 'State': {'Running': True},
            'HostConfig': {'NetworkMode': 'none', 'PortBindings': {}},
            'Config': {'Labels': {'org.arcade.study': 'A-148'}}}]
        return subprocess.CompletedProcess(command, 0, json.dumps(value).encode(), b'')
    assert command[:len(transport.DOCKER)] == transport.DOCKER and 'run' in command
    command = list(command)
    command[command.index('--network') + 1] = 'none'
    return real_run(command, **kwargs)
with patch.object(Path, 'read_bytes', return_value=legacy), patch.object(subprocess, 'run', side_effect=isolated):
    runpy.run_path(transport.__file__, run_name='__main__')
'''
        with tempfile.TemporaryDirectory() as directory:
            broken_main = {**item, 'config': {**item['config'], 'transport': 'approved-container'},
                           'journal': str(Path(directory) / 'main-failure.jsonl')}
            result = subprocess.run([sys.executable, '-B', '-c', script], input=transport.packed(broken_main),
                capture_output=True, timeout=60, cwd=str(Path(transport.__file__).parents[2]))
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr, b'')
            events = [json.loads(line) for line in Path(broken_main['journal']).read_text().splitlines()]
            self.assertEqual([event['event'] for event in events], ['opened', 'failure'])
            self.assertEqual(events[-1]['phase'], 'child-load')
            self.assertEqual(events[-1]['exception'], 'SyntaxError')
            self.assertEqual(events[-1]['exit_code'], 1)
            self.assertNotIn('ledger', events[-1])

    def test_redacted_failure(self):
        secret = 'Bearer synthetic-credential invitation=synthetic-invitation C:\\Users\\Private\\secret.txt\nprompt: synthetic private prompt\n' * 100
        item = {'request_id': 'b85dbb52-1794-4c88-bcfb-0331937e5051',
                'config': local.offline_config(), 'payload': None}
        with tempfile.TemporaryDirectory() as directory:
            item['journal'] = str(Path(directory) / 'request.jsonl')
            failures = [
                FileNotFoundError(secret),
                subprocess.TimeoutExpired(['synthetic', secret], 1, output=secret.encode(), stderr=secret.encode()),
                subprocess.CalledProcessError(71, ['synthetic', secret], output=secret.encode(), stderr=secret.encode()),
                RuntimeError(secret)]
            for error in failures:
                with self.subTest(kind=type(error).__name__):
                    with patch.object(transport.subprocess, 'run', side_effect=error):
                        with self.assertRaises(transport.TransportFailure) as caught:
                            transport.run(item)
                    self.assertNotIn(secret[:30], str(caught.exception))
                    diagnostic = json.loads(Path(item['journal']).read_text().splitlines()[-1])
                    self.assertEqual(diagnostic['request_id'], item['request_id'])
                    self.assertEqual(diagnostic['exit_code'], getattr(error, 'returncode', None))
                    self.assertEqual(diagnostic['outcome'], 'unknown')
                    self.assertEqual(diagnostic['phase'], 'child-launch' if isinstance(error, OSError) else 'child-response')
                    self.assertEqual(diagnostic['exception'], 'unknown' if type(error) is RuntimeError else type(error).__name__)
            for result in [subprocess.CompletedProcess([], 1, secret.encode(), secret.encode()),
                           subprocess.CompletedProcess([], 1, json.dumps({'failure': {
                               'phase': secret, 'exception': secret, 'payload': secret}}).encode(), secret.encode()),
                           subprocess.CompletedProcess([], 0, b'{}', secret.encode())]:
                with patch.object(transport, 'docker', return_value=result):
                    with self.assertRaises(transport.TransportFailure) as caught:
                        transport.worker_run(transport.worker_input(item), 'none')
                transport.retain_failure(item, caught.exception.diagnostic)
            # Exercise the real child entry and retain its failure after it exits.
            child = {**item, 'journal': str(Path(directory) / 'child.jsonl'),
                     'config': {**item['config'], 'endpoint': 'unregistered'}, 'payload': {'synthetic': True}}
            with self.assertRaises(transport.TransportFailure):
                transport.run(child)
            events = [json.loads(line) for line in Path(child['journal']).read_text().splitlines()]
            self.assertEqual(events[0]['event'], 'opened')
            self.assertFalse(any(event['event'] == 'closed' for event in events))
            self.assertTrue(any(event.get('exception') == 'ValueError' for event in events))
            text = Path(item['journal']).read_text()
            for forbidden in ('synthetic-credential', 'synthetic-invitation', 'Private', 'synthetic private prompt', 'payload', 'wire'):
                self.assertNotIn(forbidden, text)
            events = [json.loads(line) for line in text.splitlines()]
            self.assertTrue(any(event['stdout']['truncated'] is True for event in events))
            self.assertTrue(any(event['stderr']['truncated'] == 'unknown' for event in events))
            self.assertTrue(all(len(transport.packed(event)) < 700 for event in events))
            self.assertTrue(all(set(event) == {'event', 'schema', 'request_id', 'phase', 'exit_code',
                                             'exception', 'outcome', 'stdout', 'stderr'} for event in events))

        # The authenticated entry never turns a failed child into a zero-send receipt.
        from test_read_access_local import Acceptance as LocalAcceptance
        journey = LocalAcceptance('test_dispatch_evidence')
        journey.setUp()
        try:
            real_run = transport.subprocess.run
            def crash(command, **kwargs):
                if str(command[-1]).endswith('transport.py'):
                    raise subprocess.TimeoutExpired(command, 1, output=secret.encode(), stderr=secret.encode())
                return real_run(command, **kwargs)
            with patch.object(transport.subprocess, 'run', side_effect=crash):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    journey.ask('hr')
            self.assertEqual(json.load(error.exception), {'error': 'Local request rejected; no automatic retry.'})
            unresolved = journey.app.store.unresolved_admissions()
            self.assertEqual(len(unresolved), 1)
            self.assertIsNone(unresolved[0]['receipt'])
            journal = journey.app.store.root / 'transport-windows' / (unresolved[0]['request_id'] + '.jsonl')
            self.assertEqual([json.loads(line)['event'] for line in journal.read_text().splitlines()], ['failure'])
            report = local.inspect_stage(local.Store(journey.app.store.root, readonly=True))
            self.assertNotIn('synthetic-credential', json.dumps(report))
            with self.assertRaisesRegex(ValueError, 'unresolved'):
                journey.app.store.guard(journey.app.fingerprint)
        finally:
            journey.tearDown()
