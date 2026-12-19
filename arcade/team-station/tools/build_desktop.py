"""Build on the target OS/architecture; never copies station secrets or results."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import zipfile
import ast
import importlib.util
import os

import build_release
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
from check_packaging_branding import check_sources, check_asset_dir, provenance


def build(output, worker=False):
    check_sources(build_release.ROOT.parent)
    if sys.version_info[:2] != (3, 12): raise ValueError('Build with Python 3.12 on the target OS and architecture')
    output = Path(output).resolve()
    output.mkdir(exist_ok=False, parents=True)
    source_zip = output / 'source.zip'
    build_release.release(source_zip)
    payload = output / 'payload'
    with zipfile.ZipFile(source_zip) as archive:
        archive.extractall(payload)
    source = payload / 'team-station'
    check_asset_dir(source / 'assets', build_release.ROOT.parent)
    # Experiment inputs are intentionally editable. Runtime code remains build-verified.
    manifest = {p.relative_to(source).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in source.rglob('*') if p.is_file() and (p.suffix == '.py' or p.name in ('VERSION.json', 'compose.yaml', 'compose.vm.yaml', 'dashboard-template.html') or p.parts[-2] == 'catalog')}
    launcher = output / 'launch.py'
    launcher_text = '''import sys, json, hashlib, importlib, tempfile
from pathlib import Path
import tkinter as tk
from tkinter import messagebox
base = Path(sys.executable).parent
if sys.platform == 'darwin' and base.name == 'MacOS':
    base = base.parents[2]
root = base / 'station'
expected = ''' + repr(manifest) + '''
try:
    if '/AppTranslocation/' in str(sys.executable):
        raise ValueError('Move the whole extracted ARCADE folder to a permanent local folder, then open it again. Keep station beside the app.')
    for name, digest in expected.items():
        path = root / name
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('Package file differs: ' + name + '. Extract the complete original package; keep evidence separately.')
    # Do not import executable code from the launch directory or user search paths.
    for path in root.rglob('*'):
        if path.suffix in ('.py', '.pyw', '.pyc', '.pyd', '.so') and path.relative_to(root).as_posix() not in expected:
            raise ValueError('Unexpected executable file in station: ' + path.name + '. Use a clean package.')
    sys.dont_write_bytecode = True
    sys.path = [p for p in sys.path if p and str(getattr(sys, '_MEIPASS', 'unlikely')) in p] + [str(root)]
    with tempfile.TemporaryDirectory(prefix='arcade-cache-') as cache:
        sys.pycache_prefix = cache
        importlib.import_module('arcade_app').main()
except Exception as error:
    window=tk.Tk();window.withdraw()
    messagebox.showerror('ARCADE could not start',str(error) if isinstance(error,ValueError) else type(error).__name__)
    window.destroy()
'''
    if worker:
        launcher_text = launcher_text.replace("importlib.import_module('arcade_app').main()", "importlib.import_module('desktop_bridge').serve()")
        launcher_text = launcher_text.replace("    window=tk.Tk();window.withdraw()\n    messagebox.showerror('ARCADE could not start',str(error) if isinstance(error,ValueError) else type(error).__name__)\n    window.destroy()", "    print(json.dumps({'ok': False, 'message': 'Package verification failed. Re-extract the complete release.'}), flush=True)\n    sys.exit(1)")
    launcher.write_text(launcher_text, encoding='utf-8')
    local_modules = {p.stem for p in source.glob('*.py')} | {'build_release'}
    imports = set()
    for file in source.rglob('*.py'):
        for node in ast.walk(ast.parse(file.read_text(encoding='utf-8'))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            imports.update(name for name in names if name.split('.')[0] not in local_modules)
    hidden = []
    for name in sorted(imports):
        if importlib.util.find_spec(name) is not None:
            hidden.extend(['--hidden-import', name])
    env = os.environ.copy()
    conda_dlls = Path(sys.base_prefix) / 'Library/bin'
    if conda_dlls.is_dir():
        # A venv over conda loses its DLL discovery path during freezing.
        env['PATH'] = str(conda_dlls) + os.pathsep + env.get('PATH', '')
    app_name = 'ARCADE-worker' if worker else 'ARCADE'
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--console' if worker else '--windowed', '--onedir',
                    '--icon', str(source / 'assets' / ('arcade.icns' if platform.system() == 'Darwin' else 'arcade.ico')),
                    '--name', app_name, '--distpath', str(output/'dist'), '--workpath', str(output/'work'),
                    '--specpath', str(output), '--hidden-import', 'tkinter.ttk', '--hidden-import', 'tkinter.filedialog',
                    '--hidden-import', 'tkinter.simpledialog', '--hidden-import', 'tkinter.messagebox',
                    '--hidden-import', 'http.server', '--hidden-import', 'http.client', '--hidden-import', 'urllib.request',
                    '--hidden-import', 'zipfile', '--hidden-import', 'csv', '--hidden-import', 'unittest',
                    *hidden, str(launcher)], check=True, env=env)
    distribution = output/'dist'
    if platform.system() == 'Darwin' and not worker:
        deliver = output/'Mac-package'; deliver.mkdir()
        shutil.copytree(distribution/'ARCADE.app',deliver/'ARCADE.app', symlinks=True)
    else:
        deliver = distribution/app_name
    shutil.copytree(source, deliver/'station')
    (deliver/'BUILD-IDENTITY.json').write_text(json.dumps({'platform':platform.system(),'architecture':platform.machine(),
        'python':platform.python_version(),'sidecars':manifest,'signed':False},indent=2),encoding='utf-8')
    (deliver/'packaging-provenance.json').write_text(json.dumps({'schema': 'arcade-packaging-provenance/1',
        **provenance(build_release.ROOT.parent), 'build_script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}, indent=2) + '\n', encoding='utf-8')
    name = str(output/('arcade-r8-'+platform.system().lower()+'-'+platform.machine().lower()))
    if platform.system() == 'Darwin' and not worker:
        archive = Path(name + '.zip')
        subprocess.run(['ditto', '-c', '-k', '--keepParent', str(deliver), str(archive)], check=True)
    else:
        archive = Path(shutil.make_archive(name, 'zip', deliver))
    archive.with_suffix('.zip.sha256').write_text(hashlib.sha256(archive.read_bytes()).hexdigest()+'  '+archive.name+'\n',encoding='ascii')
    print(archive)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('output');parser.add_argument('--worker',action='store_true');args=parser.parse_args();build(args.output,args.worker)
