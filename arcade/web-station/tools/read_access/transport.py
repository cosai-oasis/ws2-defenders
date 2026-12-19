"""Single-use local transport witness. stdin/stdout contain synthetic audit data only.

The station snapshots its adapter input separately. This fresh process records the
actual serialized send and response, or a delimited completed zero-send window.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request

MODEL = 'bonsai-2:9b'
MODEL_DIGEST = 'c8b5462f8688647fe0b53568e3c00181ada5f05300aa4bf00695f2902f4d388e'
OBSERVER = 'python@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89'
CONTAINER = 'arcade-a148-ollama'
ENGINE_IMAGE = 'ollama/ollama@sha256:1e490342dc622f97217d5fb5e518f93b4f8c9c01889f68b50d789359db1690d4'
ENDPOINT = 'http://127.0.0.1:11434'
DOCKER = ['docker', '--host', 'npipe:////./pipe/docker_engine' if os.name == 'nt' else 'unix:///var/run/docker.sock']

# The whole module is imported under an inert name; no source delimiters are used.
WORKER_BOOTSTRAP = """
import hashlib, json, sys, time
item = json.load(sys.stdin)
source = item.pop('witness_source').encode('utf-8')
digest = hashlib.sha256(source).hexdigest()
phase = 'child-load'
try:
    if digest != item.pop('witness_sha256'):
        raise ValueError('Worker digest mismatch')
    namespace = {'__name__': '_arcade_transport_worker'}
    started = time.time_ns()
    exec(compile(source, '<read-access-worker>', 'exec'), namespace)
    loaded = {'sha256': digest, 'bytes': len(source), 'started_ns': started,
              'ended_ns': time.time_ns(), 'exchange_callable': callable(namespace.get('exchange'))}
    if not loaded['exchange_callable']:
        raise ValueError('Worker exchange missing')
    item['config']['transport'] = 'loopback-worker'
    phase = 'child-response'
    ledger = namespace['exchange'](item)
    ledger['worker_load'] = loaded
    print(json.dumps({'ledger': ledger}))
except Exception as error:
    safe = type(error).__name__
    if safe not in ('SyntaxError', 'ValueError', 'TypeError', 'KeyError', 'TimeoutError', 'OSError'):
        safe = 'unknown'
    print(json.dumps({'failure': {'phase': phase, 'exception': safe}}))
    sys.exit(1)
"""


class TransportFailure(Exception):
    def __init__(self, diagnostic):
        super().__init__('Transport failed; inspect protected failure metadata')
        self.diagnostic = diagnostic


def failure(item, phase, error=None, returncode=None, stdout=None, stderr=None):
    """Only fixed labels and bounded counts cross the diagnostic boundary."""
    safe = type(error).__name__
    if safe not in ('SyntaxError', 'ValueError', 'TypeError', 'KeyError', 'TimeoutError',
                    'OSError', 'FileNotFoundError', 'PermissionError', 'TimeoutExpired',
                    'CalledProcessError', 'JSONDecodeError'):
        safe = 'unknown'
    def stream(raw):
        if raw is None:
            return {'bytes': None, 'truncated': 'unknown'}
        size = len(raw.encode('utf-8') if isinstance(raw, str) else raw)
        return {'bytes': min(size, 4096), 'truncated': size > 4096}
    return {'event': 'failure', 'schema': 'read-access-transport-failure/1',
            'request_id': item['request_id'], 'phase': phase,
            'exit_code': returncode if type(returncode) is int else None,
            'exception': safe, 'outcome': 'unknown',
            'stdout': stream(stdout), 'stderr': stream(stderr)}


def retain_failure(item, diagnostic):
    with open(item['journal'], 'a', encoding='utf-8') as journal:
        journal.write(json.dumps(diagnostic) + '\n')
        journal.flush()
        os.fsync(journal.fileno())


def worker_input(item):
    source = Path(__file__).read_bytes()
    return {**{k: v for k, v in item.items() if k != 'journal'},
            'witness_source': source.decode('utf-8'),
            'witness_sha256': hashlib.sha256(source).hexdigest()}


def worker_run(item, network, bootstrap=WORKER_BOOTSTRAP):
    try:
        result = docker(['run', '--rm', '--pull', 'never', '--network', network,
            '--name', 'arcade-rag-' + item['request_id'], '--user', '65534:65534',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--read-only',
            '-i', OBSERVER, 'python', '-c', bootstrap], input=packed(item), timeout=180)
    except Exception as error:
        phase = 'child-launch' if isinstance(error, OSError) else 'child-response'
        raise TransportFailure(failure(item, phase, error,
            stdout=getattr(error, 'stdout', None), stderr=getattr(error, 'stderr', None))) from None
    try:
        value = json.loads(result.stdout)
        if result.returncode or 'failure' in value:
            info = value.get('failure', {})
            diagnostic = failure(item, 'child-response', returncode=result.returncode,
                                 stdout=result.stdout, stderr=result.stderr)
            if info.get('phase') in ('child-load', 'child-response'):
                diagnostic['phase'] = info['phase']
            if info.get('exception') in ('SyntaxError', 'ValueError', 'TypeError', 'KeyError', 'TimeoutError', 'OSError'):
                diagnostic['exception'] = info['exception']
            raise TransportFailure(diagnostic)
        ledger = value['ledger']
        loaded = ledger['worker_load']
        if loaded['sha256'] != item['witness_sha256'] or not loaded['exchange_callable']:
            raise ValueError('Worker load observation differs')
        return ledger
    except TransportFailure:
        raise
    except Exception as error:
        raise TransportFailure(failure(item, 'child-response', error, result.returncode,
            result.stdout, result.stderr)) from None


def run(item):
    """Retain failure even when the station cannot launch its transport process."""
    try:
        result = subprocess.run([sys.executable, '-B', str(Path(__file__))], input=packed(item),
                                capture_output=True, timeout=240, check=True)
        return json.loads(result.stdout)
    except Exception as error:
        diagnostic = failure(item, 'child-launch' if isinstance(error, OSError) else 'child-response',
            error, getattr(error, 'returncode', None), getattr(error, 'stdout', None),
            getattr(error, 'stderr', None))
        retain_failure(item, diagnostic)
        raise TransportFailure(diagnostic) from None


def docker(arguments, **kwargs):
    environment = {k: v for k, v in os.environ.items() if k not in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH')}
    return subprocess.run([*DOCKER, *arguments], env=environment, capture_output=True, **kwargs)


def packed(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('Provider redirects are forbidden')


def exchange(item):
    config = item['config']
    if config['endpoint'] != ENDPOINT or config['model'] != MODEL or config['model_digest'] != MODEL_DIGEST:
        raise ValueError('Unregistered local model or address')
    ledger = {'schema': 'read-access-transport/1', 'request_id': item['request_id'],
              'started_ns': time.time_ns(), 'complete': False, 'sends': [], 'response': None,
              'transport': config['transport'], 'model': MODEL, 'model_digest': MODEL_DIGEST}
    if item['payload'] is not None:
        wire = packed(item['payload'])
        if config['transport'] == 'offline-instrumented':
            endpoint = item['offline_endpoint']
            if not re.fullmatch(r'http://127\.0\.0\.1:[0-9]+', endpoint):
                raise ValueError('Instrumented provider must be local')
            ledger['sends'].append({'request_id': item['request_id'], 'wire': wire.decode(),
                                    'wire_sha256': hashlib.sha256(wire).hexdigest()})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            request = urllib.request.Request(endpoint + '/api/chat', data=wire,
                headers={'Content-Type': 'application/json', 'X-Request-ID': item['request_id']})
            with opener.open(request, timeout=10) as response:
                ledger['response'] = json.load(response)
        elif config['transport'] == 'approved-container':
            host_started = ledger['started_ns']
            inspected = docker(['inspect', '--type', 'container', CONTAINER], check=True, timeout=20)
            container = json.loads(inspected.stdout)[0]
            image = json.loads(docker(['image', 'inspect', ENGINE_IMAGE], check=True, timeout=20).stdout)[0]
            if (not container['State']['Running'] or container['HostConfig']['NetworkMode'] != 'none'
                    or container['HostConfig'].get('PortBindings')
                    or container['Image'] != image['Id'] or ENGINE_IMAGE not in image['RepoDigests']
                    or container['Config']['Labels'].get('org.arcade.study') != 'A-148'):
                raise ValueError('Approved isolated local service is unavailable')
            # Execute this exact witness inside the already approved network namespace.
            ledger = worker_run(worker_input(item), 'container:' + container['Id'])
            ledger['provider_window'] = {'started_ns': ledger['started_ns'], 'ended_ns': ledger['ended_ns']}
            ledger['started_ns'] = host_started
            ledger['transport'] = 'approved-container'
            ledger['container_id'] = container['Id']
        elif config['transport'] == 'loopback-worker':
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(ENDPOINT + '/api/tags', timeout=10) as response:
                catalog = json.load(response)
            matches = [m for m in catalog['models'] if m['name'] == MODEL and m['digest'] == MODEL_DIGEST]
            if len(matches) != 1:
                raise ValueError('Exact registered local model is unavailable')
            entry = {'request_id': item['request_id'], 'wire': wire.decode(),
                     'wire_sha256': hashlib.sha256(wire).hexdigest(), 'state': 'attempted'}
            ledger['sends'].append(entry)
            request = urllib.request.Request(ENDPOINT + '/api/chat', data=wire,
                headers={'Content-Type': 'application/json', 'X-Request-ID': item['request_id']})
            with opener.open(request, timeout=150) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError('Oversized local model response')
            ledger['response_raw'] = raw.decode('utf-8')
            ledger['response'] = json.loads(raw)
            entry['state'] = 'received'
        else:
            raise ValueError('Unknown transport')
    ledger['complete'] = True
    ledger['ended_ns'] = time.time_ns()
    return ledger


if __name__ == '__main__':
    # Failure/timeout leaves the station's durable pending admission unresolved.
    item = json.load(sys.stdin)
    with open(item['journal'], 'x', encoding='utf-8') as journal:
        def retain(value):
            journal.write(json.dumps(value, ensure_ascii=False) + '\n')
            journal.flush()
            os.fsync(journal.fileno())
        retain({'event': 'opened', 'request_id': item['request_id'], 'time_ns': time.time_ns(),
                'payload': item['payload'], 'transport': item['config']['transport']})
        try:
            ledger = exchange(item)
        except Exception as error:
            diagnostic = error.diagnostic if isinstance(error, TransportFailure) else failure(item, 'child-response', error)
            retain(diagnostic)
            print(json.dumps({'failure': diagnostic}))
            sys.exit(1)
        retain({'event': 'closed', 'ledger': ledger})
    print(json.dumps(ledger, ensure_ascii=False))
