"""Normal-host native installer acceptance; uses only explicit synthetic paths.

Never copies fixture keys into an app bundle. No CA trust changes or provider calls.
"""
from hashlib import sha256
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'desktop-station'), str(ROOT / 'web-station')]


def hashes():
    scopes = ('desktop-station', 'web-station', '.github/workflows')
    files = [p for s in scopes for p in (ROOT / s).rglob('*') if p.is_file() and '__pycache__' not in p.parts]
    files.append(ROOT / 'README.md')
    return {p.relative_to(ROOT).as_posix(): sha256(p.read_bytes()).hexdigest() for p in sorted(files)}


def run(installer, output, fixture_source, browser=False, arch=None):
    from desktop_backend import Backend
    import desktop_backend
    from build import pe_machine
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    install = output / 'fresh-app'
    state = output / 'private-synthetic-evidence'
    fixture = output / 'private-fixture'
    fixture.mkdir()
    for name in ('localhost.pem', 'localhost-key.pem'):
        shutil.copyfile(Path(fixture_source) / name, fixture / name)
    shutil.copyfile(fixture / 'localhost.pem', fixture / 'arcade-local-ca.pem')
    source = hashes()
    result = {'outcome': 'blocked', 'source_hashes': source, 'installer': str(Path(installer).resolve()),
              'installer_sha256': sha256(Path(installer).read_bytes()).hexdigest(), 'checks': [],
              'trust_changes': 0, 'live_calls': 0}
    # Restrict this test to an unused native uninstall identity.
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8BB2B30E-43CE-4C10-970E-C980D05868A9}_is1'):
            raise ValueError('Existing ARCADE install registration found; refuse synthetic test collision.')
    except FileNotFoundError:
        pass
    clean_env = {k: v for k, v in os.environ.items() if k not in ('PYTHONHOME', 'PYTHONPATH', 'CONDA_PREFIX', 'VIRTUAL_ENV')}
    clean_env['PATH'] = str(Path(os.environ['SystemRoot']) / 'System32')
    def setup(name):
        p = subprocess.run([str(installer), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-',
                            '/DIR=' + str(install), '/GROUP=ARCADE T03 synthetic acceptance', '/LOG=' + str(output / (name + '.log'))],
                           env=clean_env, timeout=120)
        return p.returncode
    worker = None
    backend = None
    try:
        assert setup('fresh-install') == 0
        exe = install / 'ARCADE Local Experiment.exe'
        assert exe.is_file() and (install / 'unins000.exe').is_file()
        if arch:
            machine, bits = {'x64': (0x8664, 64), 'arm64': (0xaa64, 64)}[arch]
            assert pe_machine(exe) == machine
            helper = install / '_internal/desktop-station/mkcert.exe'
            assert pe_machine(helper) == machine
            assert pe_machine(installer) == 0x8664
            helper_version = subprocess.check_output([str(helper), '-version'], env=clean_env, text=True).strip()
            assert '1.4.4' in helper_version
            result['architecture'] = {'target': arch, 'app_pe': machine, 'helper_pe': machine,
                                      'installer_pe': pe_machine(installer), 'helper_version': helper_version,
                                      'host': 'Windows ' + __import__('platform').machine()}
        link = Path(os.environ['APPDATA']) / 'Microsoft/Windows/Start Menu/Programs/ARCADE Local Experiment/ARCADE Local Experiment.lnk'
        assert link.is_file(), 'launch entry absent'
        result['launch_entry'] = str(link)
        subprocess.run([str(exe), '--smoke', str(output / 'frozen-smoke.json'), '--state', str(state), '--fixture', str(fixture)],
                       env=clean_env, check=True, timeout=90)
        smoke = json.loads((output / 'frozen-smoke.json').read_bytes())
        assert smoke['pass'] and smoke['frozen'] and smoke['version'] == '1.0.0'
        if arch:
            assert smoke['pointer_bits'] == bits
        result['checks'].append({'fresh_frozen_smoke': smoke, 'system_python_on_path': False})
        sentinel = state / 'synthetic-evidence.txt'
        sentinel.write_bytes(b'T03 synthetic retained evidence; not user data\n')
        before = {p.relative_to(state).as_posix(): sha256(p.read_bytes()).hexdigest() for p in state.rglob('*') if p.is_file()}
        assert setup('repeat-install') == 0
        assert all(sha256((state / n).read_bytes()).hexdigest() == h for n, h in before.items())
        result['checks'].append({'repeat_install_preserves_all_state': True})
        # Source control client uses the frozen worker's recorded revision, never weakens its check.
        desktop_backend.revision = lambda: smoke['revision']
        backend = Backend(state, fixture)
        backend.initialize()
        worker = subprocess.Popen([str(exe), '--worker', '--state', str(state), '--fixture', str(fixture)], env=clean_env)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if worker.poll() is not None:
                raise AssertionError('frozen worker exited before ready')
            try:
                status = backend.status()
                if status['running'] and status['pid'] == worker.pid:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(.1)
        else:
            raise AssertionError('frozen worker not ready')
        exe_hash = sha256(exe.read_bytes()).hexdigest()
        assert setup('refused-running-upgrade') != 0
        assert sha256(exe.read_bytes()).hexdigest() == exe_hash
        refused = subprocess.run([str(install / 'unins000.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'], timeout=60)
        assert refused.returncode != 0 and exe.is_file()
        result['checks'].append({'running_worker_upgrade_and_uninstall_refused': True})
        if browser:
            rows = []
            for role in ('red', 'blue', 'harness'):
                checked = subprocess.run(['node', str(ROOT / 'desktop-station/tests/host_browser.cjs')],
                    input=json.dumps({'url': backend.open_workspace(role), 'role': role,
                                      'screenshot': str(output / ('frozen-' + role + '.png'))}),
                    text=True, capture_output=True, check=True, timeout=60)
                rows.append(json.loads(checked.stdout))
            result['checks'].append({'frozen_browser_roles': rows})
        backend.stop()
        worker.wait(timeout=15)
        worker = None
        assert setup('upgrade-after-stop') == 0
        assert sentinel.read_bytes() == b'T03 synthetic retained evidence; not user data\n'
        # Actual evidence database from smoke is retained too, not merely an arbitrary file.
        assert (state / 'runs/runs.sqlite3').is_file()
        uninstalled = subprocess.run([str(install / 'unins000.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
                                     '/LOG=' + str(output / 'uninstall.log')], timeout=120)
        assert uninstalled.returncode == 0
        deadline = time.monotonic() + 15
        while exe.exists() and time.monotonic() < deadline:
            time.sleep(.1)
        assert not exe.exists() and not link.exists()
        assert sentinel.is_file() and (state / 'runs/runs.sqlite3').is_file()
        result['checks'].append({'upgrade_and_uninstall_preserve_evidence': True})
        assert hashes() == source, 'source changed during acceptance'
        result['outcome'] = 'pass'
    except Exception as exc:
        result['error'] = type(exc).__name__ + ': ' + str(exc)
        raise
    finally:
        if worker and worker.poll() is None and backend:
            # Verified idle shutdown only; never terminate arbitrary processes.
            backend.stop()
            worker.wait(timeout=15)
        (output / 'results.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('installer', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--fixture-source', type=Path, required=True)
    p.add_argument('--browser', action='store_true')
    p.add_argument('--arch', choices=('x64', 'arm64'), required=True)
    args = p.parse_args()
    run(args.installer.resolve(), args.output, args.fixture_source, args.browser, args.arch)
