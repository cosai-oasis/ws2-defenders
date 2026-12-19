"""Normal-host synthetic Tk/Edge proof. No policy flags or trust modifications."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'desktop-station'), str(ROOT / 'web-station')]
from desktop_backend import Backend
from launcher import Launcher


def hashes():
    return {p.relative_to(ROOT).as_posix(): sha256(p.read_bytes()).hexdigest()
            for scope in ('desktop-station', 'web-station') for p in sorted((ROOT / scope).rglob('*')) if p.is_file()}


def run(output, result_path=None):
    import tkinter as tk
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    before = hashes()
    result = {'outcome': 'blocked', 'source_hashes': before, 'checks': [], 'native_mac': 'pending', 'machine_trust_changes': 0}
    class Dialogs:
        @staticmethod
        def askyesno(*args, **kwargs): return True
        @staticmethod
        def askyesnocancel(*args, **kwargs): return True
        @staticmethod
        def showerror(*args, **kwargs): raise AssertionError(args)
    try:
        for scope in ('desktop-station', 'web-station'):
            suite = unittest.TestLoader().discover(str(ROOT / scope / 'tests'))
            with (output / (scope + '-tests.log')).open('w', encoding='utf-8') as log, redirect_stdout(log), redirect_stderr(log):
                checked = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
            result['checks'].append({'scope': scope, 'tests': checked.testsRun, 'pass': checked.wasSuccessful()})
            if not checked.wasSuccessful():
                raise AssertionError(scope + ' tests failed; inspect retained log')
        subprocess.run(['node', '--check', str(ROOT / 'web-station/cloud-ui/app.js')], check=True)
        with tempfile.TemporaryDirectory(prefix='arcade-T02-native-') as temporary:
            synthetic = Path(temporary)
            fixture = synthetic / 'explicit-trusted-fixture'
            fixture.mkdir()
            supplied = Path(os.environ['ARCADE_TEST_TLS_DIR'])
            # Host-supplied existing test certificate; never install new trust.
            for name in ('localhost.pem', 'localhost-key.pem'):
                shutil.copyfile(supplied / name, fixture / name)
            shutil.copyfile(fixture / 'localhost.pem', fixture / 'arcade-local-ca.pem')
            backend = Backend(synthetic / 'new-private-app', fixture)
            browser_results = []
            def opener(url):
                completed = subprocess.run(['node', str(ROOT / 'desktop-station/tests/host_browser.cjs')],
                    input=json.dumps({'url': url, 'role': selected_role[0],
                                      'screenshot': str(output / ('workspace-' + selected_role[0] + '.png'))}),
                    text=True, capture_output=True, timeout=60, check=True)
                browser_results.append(json.loads(completed.stdout))
            root = tk.Tk()
            ui = Launcher(root, backend, opener, Dialogs)
            def settle():
                deadline = time.monotonic() + 90
                ticks = 0
                while ui.busy and time.monotonic() < deadline:
                    root.update()
                    ticks += 1
                    time.sleep(.01)
                if ui.busy or ui.last_error:
                    raise AssertionError(ui.last_error or 'GUI operation timed out')
                root.update()
                return ticks
            try:
                settle()
                selected_role = ['red']
                ui.buttons['open'].invoke()
                ticks = settle()
                pid = backend.status()['pid']
                assert root.winfo_viewable() and ticks > 5
                for role in ('blue', 'harness'):
                    selected_role[0] = role
                    ui.role.set(role)
                    ui.buttons['open'].invoke()
                    settle()
                    assert backend.status()['pid'] == pid
                ui.close()  # explicit leave-running choice
                assert backend.status()['running']
                root = tk.Tk()
                ui = Launcher(root, Backend(backend.state, fixture), opener, Dialogs)
                settle()
                assert 'Running' in ui.status.get()
                ui.buttons['stop'].invoke()
                settle()
                assert not backend.status()['running']
                result.update(gui='actual Tk controls/event loop; first-run, duplicate, leave-running, relaunch and idle stop',
                              responsive_ticks=ticks, browser=browser_results, paid_calls=0)
            finally:
                if not ui.closed:
                    ui.destroy()
                if (backend.state / 'worker.json').exists():
                    backend.stop()
        result['source_unchanged'] = hashes() == before
        assert result['source_unchanged']
        result['outcome'] = 'pass'
    except Exception as exc:
        result['error'] = type(exc).__name__ + ': ' + str(exc)
        result['source_unchanged'] = hashes() == before
    Path(result_path or Path(sys.argv[1]) / 'host-results.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result['outcome'] == 'pass'


if __name__ == '__main__':
    raise SystemExit(not run(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
