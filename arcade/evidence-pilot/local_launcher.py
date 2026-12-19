"""Open the local ARCADE web station without a terminal."""

import http.client
from hashlib import sha256
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

PORT = 8446
ORIGIN = f'https://localhost:{PORT}'
ROOT = Path(__file__).resolve().parent


def browser_executable():
    if sys.platform == 'win32':
        directories = (os.environ.get(k) for k in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'))
        paths = [Path(d) / app for d in directories if d for app in (
            'Microsoft/Edge/Application/msedge.exe', 'Google/Chrome/Application/chrome.exe')]
    else:
        paths = [base / f'{name}.app/Contents/MacOS/{name}'
                 for base in (Path('/Applications'), Path.home() / 'Applications')
                 for name in ('Microsoft Edge', 'Google Chrome')]
    browser = next((p for p in paths if p.is_file()), None)
    if browser is None:
        raise ValueError('Install Microsoft Edge or Google Chrome, then reopen ARCADE.')
    return browser


def worker_args(state):
    return ['--members', str(state / 'members.sqlite3'), '--store', str(state / 'runs'),
            '--origin', ORIGIN, '--port', str(PORT), '--tls-cert', str(state / 'localhost.pem'),
            '--tls-key', str(state / 'localhost-key.pem')]


def station_ready(cert):
    from evidence_station import PILOT_WORKER_REVISION

    try:
        with socket.create_connection(('127.0.0.1', PORT), timeout=1):
            pass
    except (ConnectionRefusedError, TimeoutError):
        return False
    context = None
    if sys.platform == 'darwin':
        from mac_pilot_tls import local_context

        try:
            context = local_context(cert)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError('macOS could not verify the localhost certificate in Keychain.') from exc
    conn = http.client.HTTPSConnection('localhost', PORT, timeout=3, context=context)
    try:
        conn.connect()
        expected = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding='ascii'))
        if conn.sock.getpeercert(binary_form=True) != expected:
            raise ValueError('Port 8446 belongs to another service. Ask Harness before continuing.')
        conn.request('GET', '/')
        response = conn.getresponse()
        if response.status != 200 or response.getheader('X-Arcade-Pilot-Revision') != PILOT_WORKER_REVISION:
            raise ValueError('Port 8446 is running an incompatible ARCADE station. Let active runs finish, then stop the old station before reopening ARCADE.')
        return True
    except (OSError, http.client.HTTPException) as exc:
        platform_help = ('Check Keychain approval.' if sys.platform == 'darwin'
                         else 'Check whether the Windows certificate approval completed.')
        raise ValueError('Local HTTPS could not be verified. '+platform_help+
                         ' Fully quit and reopen your browser, then try ARCADE again. If it persists, send Harness this error.') from exc
    finally:
        conn.close()


def prepare_certificate(state, parent):
    from tkinter import messagebox

    cert, key = state / 'localhost.pem', state / 'localhost-key.pem'
    is_mac = sys.platform == 'darwin'
    ca = state / 'arcade-local-ca.pem'
    if cert.is_file() and key.is_file():
        if is_mac:
            from mac_pilot_tls import verify_trust
            try:
                verify_trust(cert)
            except (OSError, subprocess.SubprocessError):
                if not ca.is_file():
                    raise ValueError('macOS does not trust the local certificate and the matching public certificate is missing. Ask Harness.') from None
                if not messagebox.askyesno('Retry local HTTPS approval',
                                           'Try the macOS Keychain approval again? The existing localhost certificate will be reused.', parent=parent):
                    return False
                approve_mac_certificate(ca, cert)
        return True
    if cert.exists() or key.exists():
        raise ValueError('The local certificate is incomplete. Ask Harness to repair it.')
    platform_label = 'macOS Keychain' if is_mac else 'Windows account'
    if not messagebox.askyesno('Set up local HTTPS',
                              f'ARCADE needs to set up local HTTPS in your {platform_label}. '
                              'This is a one-time step. Approve the system prompt if it appears.', parent=parent):
        return False
    helper = ROOT / 'mkcert.exe'
    # The CA signing key is only needed to issue this one localhost certificate.
    with TemporaryDirectory(prefix='setup-', dir=state) as temporary:
        staging = Path(temporary)
        local_cert, local_key = staging / cert.name, staging / key.name
        public_ca = staging / 'rootCA.pem'
        try:
            if is_mac:
                from mac_pilot_tls import generate

                generate(staging)
            else:
                env = dict(os.environ, CAROOT=str(staging), TRUST_STORES='system')
                subprocess.run([str(helper), '-install', '-cert-file', str(local_cert),
                                '-key-file', str(local_key), 'localhost'],
                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=120, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            if is_mac:
                from mac_pilot_tls import failure_code
                raise ValueError(f'Could not create the local HTTPS certificate ({failure_code(exc)}). Ask Harness.') from exc
            if public_ca.is_file():
                public_ca.replace(ca)
            raise ValueError('Local HTTPS setup did not finish. Check the system approval prompt or ask Harness.') from exc
        if not local_cert.is_file() or not local_key.is_file() or (is_mac and not public_ca.is_file()):
            raise ValueError('Local HTTPS setup did not produce a certificate and key.')
        if is_mac:
            ca.with_suffix('.sha256').write_text(sha256(public_ca.read_bytes()).hexdigest(), encoding='ascii')
        if public_ca.is_file():
            public_ca.replace(ca)
        local_key.replace(key)
        local_cert.replace(cert)
    if is_mac:
        approve_mac_certificate(ca, cert)
    return True


def approve_mac_certificate(ca, cert):
    from mac_pilot_tls import failure_code, install_trust

    pin = ca.with_suffix('.sha256')
    if not pin.is_file() or pin.read_text(encoding='ascii') != sha256(ca.read_bytes()).hexdigest():
        raise ValueError('ARCADE cannot confirm the saved CA is the one it created. Ask Harness for a certificate reset; do not import it.')
    try:
        install_trust(ca, cert)
    except (OSError, subprocess.SubprocessError) as exc:
        args = exc.cmd if isinstance(getattr(exc, 'cmd', None), tuple) else ()
        if args[:1] != ('/usr/bin/security',):
            raise ValueError('ARCADE could not check the saved localhost certificate. Ask Harness before importing it.') from None
        step = 'verification' if args[1:2] == ('verify-cert',) else 'approval'
        raise ValueError(f'Keychain {step} did not finish ({failure_code(exc)}).\n\n'
                         'Reopen ARCADE to retry. If no prompt appears, follow the Keychain recovery steps '
                         'in START-HERE.md for this exact public certificate:\n' + str(ca)) from None


def start_station(state):
    cert = state / 'localhost.pem'
    if station_ready(cert):
        return
    command = [sys.executable]
    if not getattr(sys, 'frozen', False):
        command.append(str(Path(__file__).resolve()))
    if sys.platform == 'win32':
        options = {'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        options = {'start_new_session': True}
    child = subprocess.Popen([*command, '--worker', *worker_args(state)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if station_ready(cert):
            return
        if child.poll() is not None:
            break
        time.sleep(.2)
    raise ValueError('ARCADE could not start on port 8446. See launcher.log in the local pilot folder.')


def open_workspace(state, browser, role):
    import cloud_members

    members = cloud_members.Members(state / 'members.sqlite3')
    token = members.issue(role, role.title() + ' local pilot', [role])
    profile = state / 'browser-profiles' / role
    subprocess.Popen([str(browser), f'--user-data-dir={profile}', '--no-first-run', '--new-window',
                      ORIGIN + '/join#' + token], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    if sys.argv[1:2] == ['--worker']:
        from contextlib import redirect_stderr, redirect_stdout
        import traceback

        args = sys.argv[2:]
        log_path = Path(args[args.index('--store') + 1]).parent / 'launcher.log'
        with log_path.open('a', encoding='utf-8') as log, redirect_stdout(log), redirect_stderr(log):
            try:
                import evidence_station
                evidence_station.main(args)
            except Exception:
                traceback.print_exc()
                raise SystemExit(1)
        return
    import tkinter as tk
    from tkinter import messagebox, ttk

    if os.name != 'nt':
        os.umask(0o077)
    state = Path.home() / '.arcade-local-pilot'
    root = tk.Tk()
    root.title('ARCADE Local Pilot')
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=24)
    panel.grid()
    ttk.Label(panel, text='ARCADE Local Pilot', font=('TkDefaultFont', 16, 'bold')).grid(sticky='w')
    ttk.Label(panel, text='Open your team workspace in the browser.\nHarness can check saved comparison evidence.',
              padding=(0, 8)).grid(sticky='w')
    status = tk.StringVar(value='Choose your team to begin.')
    buttons = []

    def launch(role):
        for button in buttons:
            button.state(['disabled'])
        status.set('Preparing the local station…')
        root.update_idletasks()
        try:
            browser = browser_executable()
            state.mkdir(mode=0o700, exist_ok=True)
            if prepare_certificate(state, root):
                start_station(state)
                open_workspace(state, browser, role)
                status.set(f'{role.title()} invitation opened in its browser profile. Confirm your team and select Activate workspace.')
            else:
                status.set('HTTPS setup was cancelled. Choose your team again when ready to approve local HTTPS.')
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            status.set('The workspace could not open.')
            messagebox.showerror('ARCADE', str(exc), parent=root)
        finally:
            for button in buttons:
                button.state(['!disabled'])

    for role in ('red', 'blue', 'harness'):
        button = ttk.Button(panel, text='Open ' + role.title(), command=lambda role=role: launch(role))
        button.grid(sticky='ew', pady=3)
        buttons.append(button)
    ttk.Label(panel, textvariable=status, padding=(0, 8), wraplength=340).grid(sticky='w')
    root.mainloop()


if __name__ == '__main__':
    main()
