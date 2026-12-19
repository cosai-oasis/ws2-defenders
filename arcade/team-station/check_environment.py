"""Read-only local metadata preflight; run after starting the station in SAFE mode."""
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parent
PROBE = """import json, os, platform
from urllib.request import build_opener, ProxyHandler
if os.environ.get('ARCADE_LIVE') != '0':
    raise ValueError('Start the station in SAFE mode before preflight')
base = os.environ.get('OLLAMA_URL', '')
if base not in ('http://host.docker.internal:11434', 'http://ollama:11434'):
    raise ValueError('Not the local reference Ollama route')
opener = build_opener(ProxyHandler({}))
out = {'container_arch': platform.machine()}
for path in ('version', 'tags'):
    with opener.open(base + '/api/' + path, timeout=10) as response:
        out[path] = json.load(response)
print(json.dumps(out))
"""


def command(args, stage='Docker metadata probe'):
    try:
        result = subprocess.run(args, cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=45)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(stage + ' timed out; inspect Docker Desktop locally') from exc
    if result.returncode:
        # Native errors may contain local paths or configuration; keep the shared receipt minimal.
        raise ValueError(stage + ' failed; inspect Docker Desktop and start SAFE mode first')
    return result.stdout.strip()


def host_metadata():
    opener = build_opener(ProxyHandler({}))
    result = {}
    for path in ('version', 'tags'):
        try:
            with opener.open('http://127.0.0.1:11434/api/' + path, timeout=10) as response:
                result[path] = json.load(response)
        except OSError as exc:
            raise ValueError('Ollama is unreachable. Open the Ollama app, then check again.') from exc
    return result


def validate_metadata(data, pins):
    if data['version']['version'] != pins['ollama_version']:
        raise ValueError('Ollama version differs from frozen pins; do not edit pins to pass')
    for name, digest in pins['models'].items():
        matches = [m for m in data['tags']['models'] if m.get('name') == name]
        if len(matches) != 1 or matches[0].get('digest') != digest:
            raise ValueError('Missing or changed pinned model: ' + name)


def check(station_context=None):
    if sys.version_info[:2] != (3, 12):
        raise ValueError('Use Python 3.12 for this reference kit')
    if platform.system() not in ('Windows', 'Darwin', 'Linux'):
        raise ValueError('Unsupported station operating system')
    if platform.system() == 'Linux' and not (ROOT/'vm-profile.json').is_file():
        raise ValueError('Use the VM preparation workflow on Linux')
    if not (ROOT / 'model-pins.json').is_file():
        raise ValueError('Save the station profile first, then start SAFE.')
    pins = json.loads((ROOT / 'model-pins.json').read_text('utf-8'))
    if station_context is None:
        from station import Station
        station_context = lambda: Station(ROOT).ownership('Preflight')
    station = station_context()
    binary = station['docker']
    engine = command([binary, 'info', '--format', '{{.OSType}}/{{.Architecture}}'], 'Docker engine query')
    if engine not in ('linux/aarch64', 'linux/arm64', 'linux/x86_64', 'linux/amd64'):
        raise ValueError('Use a native Linux-container Docker Desktop engine')
    arm = {'arm64', 'aarch64'}
    x64 = {'amd64', 'x86_64'}
    host_arch = platform.machine().lower()
    engine_arch = engine.split('/')[1]
    if not any(host_arch in family and engine_arch in family for family in (arm, x64)):
        raise ValueError('Python interpreter architecture (' + host_arch + ') differs from Docker engine ('
                         + engine_arch + '); use native-architecture Python 3.12 and PowerShell, not Rosetta/emulation')
    try:
        metadata = host_metadata()
    except OSError as exc:
        raise ValueError('Host Ollama unreachable at 127.0.0.1:11434; start the native Ollama app') from exc
    validate_metadata(metadata, pins)
    container = json.loads(command([binary, 'exec', station['evidence'], 'python', '-B', '-c', PROBE],
                                   'SAFE container metadata probe'))
    validate_metadata(container, pins)
    if not any(container.get('container_arch', '').lower() in family and engine_arch in family
               for family in (arm, x64)):
        raise ValueError('Gateway container and Docker engine architectures differ')
    return {'schema': 'arcade-environment-preflight/1', 'host_os': platform.system(),
            'host_arch': platform.machine(), 'python': platform.python_version(),
            'docker_engine': engine, 'container_arch': container['container_arch'],
            'ollama_version': pins['ollama_version'],
            'metadata_preflight_passed': True, 'real_rag_acceptance': False,
            'provenance_authenticated': False,
            'note': 'Metadata only. Owner must run real import/compare; no memory or throughput admission.'}


if __name__ == '__main__':
    try:
        print(json.dumps(check(), indent=2))
    except Exception as exc:
        print('Preflight stopped: ' + (str(exc) if type(exc) is ValueError else type(exc).__name__), file=sys.stderr)
        raise SystemExit(1)
