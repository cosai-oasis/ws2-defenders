"""Tk entry point. The same bundled executable also implements --worker."""
import argparse
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

sys.dont_write_bytecode = True

from desktop_backend import Backend, WEB


def open_browser(backend, url):
    if sys.platform == 'win32':
        roots = [os.environ.get(k) for k in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA')]
        candidates = [Path(root) / name for root in roots if root for name in
                      ('Microsoft/Edge/Application/msedge.exe', 'Google/Chrome/Application/chrome.exe')]
    else:
        candidates = [base / f'{name}.app/Contents/MacOS/{name}'
                      for base in (Path('/Applications'), Path.home() / 'Applications')
                      for name in ('Microsoft Edge', 'Google Chrome')]
    browser = next((p for p in candidates if p.is_file()), None)
    if not browser:
        raise ValueError('Install Microsoft Edge or Chrome, then use Open workspace again. The worker and saved data are retained.')
    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    subprocess.Popen([str(browser), '--user-data-dir=' + str(backend.state / 'browser-profile'),
                      '--no-first-run', '--new-window', url], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)


class Launcher:
    def __init__(self, root, backend, opener=None, dialogs=None):
        import tkinter as tk
        from tkinter import messagebox, ttk
        self.root, self.backend = root, backend
        self.dialogs = dialogs or messagebox
        self.opener = opener or (lambda url: open_browser(backend, url))
        self.results = queue.Queue()
        self.busy = False
        self.last_error = ''
        self.after_id = None
        self.closed = False
        root.title('ARCADE Local Experiment')
        self.icon = tk.PhotoImage(file=str(WEB / 'assets/arcade-64.png'))
        root.iconphoto(True, self.icon)
        root.protocol('WM_DELETE_WINDOW', self.close)
        panel = ttk.Frame(root, padding=22)
        panel.grid(sticky='nsew')
        ttk.Label(panel, text='ARCADE Local Experiment', font=('TkDefaultFont', 16, 'bold')).grid(sticky='w')
        ttk.Label(panel, text='Private local roles only — not verified team identity.\nNo autostart. Keep this computer awake for schedules.',
                  wraplength=490).grid(sticky='w', pady=8)
        self.role = tk.StringVar(value='red')
        self.roles = ttk.Combobox(panel, textvariable=self.role, values=('red', 'blue', 'harness'), state='readonly')
        self.roles.grid(sticky='ew', pady=4)
        self.live = tk.BooleanVar(value=False)
        self.live_widget = ttk.Checkbutton(panel, text='Enable live requests (uses your personal quota)', variable=self.live)
        self.live_widget.grid(sticky='w', pady=4)
        ttk.Label(panel, text='SAFE is the default. Live mode still requires your browser key, model selection and an explicit request. Keys stay in memory; startup makes no paid call.',
                  wraplength=490).grid(sticky='w', pady=8)
        self.status = tk.StringVar(value='First run: choose a local role, then Start / Open workspace.')
        self.buttons = {}
        for name, label, action in (
            ('open', 'Start / Open workspace', self.open), ('status', 'Refresh status', self.refresh),
            ('stop', 'Stop when idle', self.stop), ('errors', 'View concise error', self.show_error),
            ('export', 'Export sanitized diagnostics', self.export)):
            button = ttk.Button(panel, text=label, command=action)
            button.grid(sticky='ew', pady=3)
            self.buttons[name] = button
        ttk.Label(panel, textvariable=self.status, wraplength=490, padding=(0, 10)).grid(sticky='w')
        self.after_id = root.after(50, self.drain)
        self.submit(self.initial_status, self.loaded)

    def initial_status(self):
        self.backend.initialize()
        return self.backend.config, self.backend.status()

    def loaded(self, value):
        config, status = value
        self.role.set(config['role'])
        self.live.set(bool(status['live']) if status['running'] else False)
        self.present(status)

    def submit(self, operation, done):
        if self.busy:
            return
        self.busy = True
        for button in self.buttons.values():
            button.state(['disabled'])
        self.roles.state(['disabled'])
        self.live_widget.state(['disabled'])
        self.status.set('Working… This window remains responsive.')
        def execute():
            try:
                self.results.put((done, operation(), None))
            except Exception as exc:
                self.results.put((done, None, exc))
        threading.Thread(target=execute, daemon=False).start()

    def drain(self):
        try:
            done, value, exc = self.results.get_nowait()
        except queue.Empty:
            pass
        else:
            self.busy = False
            for button in self.buttons.values():
                button.state(['!disabled'])
            self.roles.state(['!disabled', 'readonly'])
            self.live_widget.state(['!disabled'])
            if exc:
                code = self.backend.retain_error(exc)
                # Product errors are deliberately actionable; unknown exceptions expose a code only.
                detail = str(exc) if isinstance(exc, ValueError) else 'Operation failed. Refresh status before retrying; saved data was retained.'
                self.last_error = detail + ' [' + code + ']'
                self.status.set(self.last_error)
                self.dialogs.showerror('ARCADE — action required', self.last_error, parent=self.root)
            else:
                done(value)
        if not self.closed:
            self.after_id = self.root.after(50, self.drain)

    def present(self, status):
        self.status.set(('Running — ' + ('LIVE enabled' if status['live'] else 'SAFE') +
                         f"; active work: {status['active']}. Closing this launcher leaves the worker manageable here."
                         if status['running'] else 'Stopped. Choose your local role and Start / Open workspace.'))

    def open(self):
        role, live = self.role.get(), self.live.get()
        if live and not self.dialogs.askyesno('Enable live requests?',
                'Allow paid calls only after you enter your personal key and choose a model/request in the workspace? Setup/start itself makes no call.', parent=self.root):
            self.live.set(False)
            return
        # Readiness checks are local file/TLS parsing, never trust-changing operations.
        try:
            ready = self.backend.certificate_ready()
        except Exception as exc:
            self.submit(lambda exc=exc: (_ for _ in ()).throw(exc), self.present)
            return
        consent = ready or bool(self.backend.fixture) or self.dialogs.askyesno('Approve local HTTPS setup',
            'Create a private localhost certificate and approve its certificate authority for this Windows account or macOS login Keychain? This changes local certificate trust once. Cancel leaves experiments untouched.', parent=self.root)
        if not consent:
            self.status.set('HTTPS approval cancelled. No worker started. Retry when ready.')
            return
        def execute():
            self.backend.provision()
            result = self.backend.start(role, live)
            self.opener(self.backend.open_workspace(role))
            return result
        self.submit(execute, self.present)

    def refresh(self):
        self.submit(self.backend.status, self.present)

    def stop(self):
        self.submit(self.backend.stop, self.present)

    def show_error(self):
        history = self.backend.state / 'launcher-errors.log'
        previous = ''
        if history.is_file():
            with history.open('rb') as stream:
                stream.seek(max(0, history.stat().st_size - 2048))
                previous = stream.read(2048).decode('utf-8', errors='replace')
        self.dialogs.showinfo('Concise error', self.last_error or
                             ('Retained private error codes:\n' + previous if previous else 'No retained launcher errors.'), parent=self.root)

    def export(self):
        from tkinter import filedialog
        target = filedialog.asksaveasfilename(parent=self.root, defaultextension='.json', initialfile='arcade-diagnostics.json')
        if target:
            self.submit(lambda: self.backend.export_diagnostics(target), lambda _: self.status.set('Sanitized diagnostic summary exported. No keys, sessions, prompts, state paths or raw logs included.'))

    def destroy(self):
        self.closed = True
        if self.after_id:
            self.root.after_cancel(self.after_id)
        self.root.destroy()

    def close(self):
        if self.busy:
            self.status.set('An operation is still running. Wait for its result before closing; no worker was terminated.')
            return
        choice = self.dialogs.askyesnocancel('Close ARCADE launcher',
            'Yes: leave the background worker running; reopen this app to manage it.\nNo: stop only if idle, then close.\nCancel: keep this window open.\nAccepted schedules need this computer awake.', parent=self.root)
        if choice is True:
            self.destroy()
        elif choice is False:
            self.submit(self.backend.stop, lambda _: self.destroy())


def main():
    if os.name != 'nt':
        os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--state', type=Path)
    parser.add_argument('--fixture', type=Path, help='Explicit offline test certificate fixture only; never bypasses TLS verification.')
    parser.add_argument('--smoke', type=Path, help='Write explicit offline frozen acceptance results; requires --state and --fixture.')
    parser.add_argument('--check-duke-tls', type=Path, help='Explicit keyless Duke HTTPS check; writes a result without launching a workspace.')
    args = parser.parse_args()
    if args.check_duke_tls:
        import json
        from time import monotonic
        import duke_client
        started = monotonic()
        metrics = {'phase': 'setup'}
        try:
            result = {'pass': True, 'message': duke_client.probe(metrics=metrics)}
        except duke_client.CheckError as exc:
            result = {'pass': False, 'message': str(exc)}
        result.update(metrics, elapsed_ms=round((monotonic() - started) * 1000))
        args.check_duke_tls.write_text(json.dumps(result, indent=2), encoding='utf-8')
        raise SystemExit(0 if result['pass'] else 1)
    from contextlib import nullcontext
    from distribution import installation_lease, lease_path
    if args.smoke and (not args.state or not args.fixture):
        parser.error('--smoke requires private --state and explicit --fixture')
    if getattr(sys, 'frozen', False) and sys.platform == 'darwin' and not args.worker and not args.smoke:
        import tkinter as tk
        from tkinter import messagebox
        from distribution import mac_install
        root = tk.Tk()
        root.withdraw()
        try:
            if mac_install(root):
                return
        except Exception:
            messagebox.showerror('ARCADE installation refused', 'Close all ARCADE launchers and stop the worker before installing. Existing files and evidence were retained.', parent=root)
            return
        finally:
            root.destroy()
    lease = installation_lease(lease_path()) if getattr(sys, 'frozen', False) else nullcontext()
    try:
        with lease:
            return run(args)
    except OSError:
        if not args.worker:
            from tkinter import messagebox
            messagebox.showerror('ARCADE unavailable', 'Installation is being changed or cannot be locked. Wait for installation to finish, then reopen the app.')
        raise SystemExit(1)


def run(args):
    if args.smoke:
        from distribution import smoke
        smoke(args.smoke, args.state, args.fixture)
        return
    backend = Backend(args.state, args.fixture)
    if args.worker:
        try:
            backend.initialize()
            from desktop_worker import serve
            serve(backend.state, args.fixture)
        except Exception as exc:
            backend.retain_error(exc)
            raise SystemExit(1)
    else:
        import tkinter as tk
        root = tk.Tk()
        Launcher(root, backend)
        root.mainloop()


if __name__ == '__main__':
    main()
