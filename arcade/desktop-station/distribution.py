"""Frozen resource verification and installation leases shared with native installers."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

VERSION = '1.0.0'
NAME = 'ARCADE Local Experiment'


@contextmanager
def installation_lease(path, exclusive=False):
    """Readers are app/worker lifetimes; replacement takes a nonblocking writer."""
    path = Path(path)
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        api.CreateFileW.restype = wintypes.HANDLE
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        # Existing lock belongs to the install, not to evidence/state.
        handle = api.CreateFileW(str(path), 0xC0000000 if exclusive else 0x80000000,
                                 0 if exclusive else 1, None, 3, 0x80, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            api.CloseHandle(handle)
    else:
        import fcntl
        with path.open('a+b') as stream:
            fcntl.flock(stream, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def lease_path():
    if sys.platform == 'win32':
        return Path(sys.executable).parent / 'install.lock'
    folder = Path.home() / 'Library/Caches/ARCADE-Experiment-Installer'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder / 'install.lock'


def verify_resources(root=None):
    root = Path(root or getattr(sys, '_MEIPASS', Path(__file__).parent.parent))
    manifest = json.loads((root / 'build-manifest.json').read_bytes())
    for name, expected in manifest['files'].items():
        target = root / name
        if not target.is_file() or sha256(target.read_bytes()).hexdigest() != expected:
            raise ValueError('Bundled resource mismatch: ' + name)
    return manifest


def mac_install(root):
    """A mounted app offers a native per-user copy before starting any worker."""
    import shutil
    import subprocess
    import tempfile
    from tkinter import messagebox
    source = Path(sys.executable).resolve().parents[2]
    target = Path.home() / 'Applications' / (NAME + '.app')
    if source == target.resolve():
        return False
    if not messagebox.askyesno(NAME, 'Install or update ARCADE in your user Applications folder? '
            'Close every ARCADE launcher and stop its worker first. Experiments and private certificates are retained.', parent=root):
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise ValueError('Installation target is a link. No app was replaced.')
    with installation_lease(lease_path(), exclusive=True):
        with tempfile.TemporaryDirectory(prefix='.arcade-install-', dir=target.parent) as temporary:
            staged = Path(temporary) / target.name
            shutil.copytree(source, staged, symlinks=True)
            old = Path(temporary) / 'previous.app'
            if target.exists():
                if not (target / 'Contents/Resources/build-manifest.json').is_file() and not (target / 'Contents/Frameworks/build-manifest.json').is_file():
                    raise ValueError('Existing app is unrecognized. Nothing was replaced.')
                target.rename(old)
            try:
                staged.rename(target)
            except OSError:
                if old.exists():
                    old.rename(target)
                raise
    messagebox.showinfo(NAME, 'Installed in your Applications folder. Open ARCADE there. '
        'To uninstall, stop the worker, quit the launcher and move the app to Trash. '
        'Your Application Support data and local certificate trust remain until you remove them explicitly.', parent=root)
    subprocess.Popen(['/usr/bin/open', str(target)])
    return True


def smoke(output, state, fixture):
    """Explicit offline acceptance seam; no CA installation or provider calls."""
    import ssl
    import tkinter as tk
    from urllib.request import urlopen
    from desktop_backend import Backend, revision
    import cases
    manifest = verify_resources()
    for case in cases.list_cases():
        cases.artifacts(case['id'])
        cases.check_policy({'clean/refund-policy.txt': (cases.corpus_dir(cases.ROOT, case['id']) / 'clean/refund-policy.txt').read_bytes()}, case['id'])
    root = tk.Tk()
    root.title(NAME + ' — offline acceptance')
    root.update()
    root.destroy()
    backend = Backend(state, fixture)
    backend.initialize()
    backend.provision()
    result = {'version': manifest['version'], 'resource_files': len(manifest['files']),
              'pointer_bits': __import__('struct').calcsize('P') * 8,
              'revision': revision(), 'frozen': bool(getattr(sys, 'frozen', False)),
              'executable': sys.executable, 'roles': []}
    try:
        backend.start()
        for role in ('red', 'blue', 'harness'):
            context = ssl.create_default_context(cafile=str(backend.state / 'arcade-local-ca.pem'))
            context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
            with urlopen(backend.open_workspace(role), context=context) as response:
                page = response.read()
                assert b'<html' in page.lower()
            result['roles'].append(role)
        result['pass'] = True
    finally:
        backend.stop()
    Path(output).write_text(json.dumps(result, indent=2), encoding='utf-8')
