"""Native experiment distribution; adapted from evidence-pilot/build.py.

Run in an isolated venv on each target OS/architecture. Outputs are never inputs.
"""
import argparse
import ast
from hashlib import sha256
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import sysconfig
import struct
from urllib.request import urlretrieve

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
sys.path.insert(0, str(REPO / 'tools'))
from check_packaging_branding import check_sources, check_asset_dir, icon_hashes
VERSION = '1.0.0'
NAME = 'ARCADE Local Experiment'
PYINSTALLER = '6.22.0'
INNO = '7.1.1'
INNO_INSTALLER_SHA256 = '8a5a6711c3766a6e5fb74f280ba0e3551e719ce94538d901fdbd1f8f9920b3f0'
INNO_COMPILER_SHA256 = 'e0f9f1dc32032650c6629f6dee41eb6d20ba140e4e3c07c25d8a24f9ba781644'
WINDOWS = {
    'win-arm64': ('arm64', '793747256c562622d40127c8080df26add2fb44c50906ce9db63b42a5280582e'),
    'win-amd64': ('amd64', 'd2660b50a9ed59eada480750561c96abc2ed4c9a38c6a24d93e30e0977631398'),
}
def windows_target(tag):
    return {'win-amd64': ('x64', 0x8664, 64, 'x64compatible'),
            'win-arm64': ('arm64', 0xaa64, 64, 'arm64')}[tag]


def pe_machine(path):
    with Path(path).open('rb') as stream:
        if stream.read(2) != b'MZ':
            raise ValueError('Not a PE executable: ' + str(path))
        stream.seek(0x3c)
        offset = struct.unpack('<I', stream.read(4))[0]
        stream.seek(offset)
        if stream.read(4) != b'PE\0\0':
            raise ValueError('Invalid PE signature: ' + str(path))
        return struct.unpack('<H', stream.read(2))[0]


def validate_runtime_input(p):
    """Refuse model/runtime payloads and private state at the source boundary."""
    parts = {part.lower() for part in p.relative_to(REPO).parts}
    name = p.name.lower()
    if (p.is_symlink() or parts.intersection({'__pycache__', '.ollama', 'models', 'blobs', 'state'})
            or name.startswith(('.env', 'sha256-')) or name in ('ollama', 'ollama.exe')
            or p.suffix.lower() in ('.gguf', '.safetensors', '.bin', '.pt', '.pth', '.onnx',
                                    '.pem', '.key', '.sqlite3', '.pfx', '.log')
            or '.sqlite3-' in name):
        raise ValueError('Unsafe runtime input: ' + str(p))


def runtime_files():
    web = REPO / 'web-station'
    result = list(web.glob('*.py'))
    for name in ('assets', 'cases', 'catalog', 'cloud-ui', 'corpus'):
        result.extend(p for p in (web / name).rglob('*') if p.is_file())
    result.extend(p for p in web.glob('*.json'))
    result.extend((ROOT / 'assets').glob('*'))
    result.extend(ROOT / name for name in ('launcher.py', 'desktop_backend.py', 'desktop_worker.py',
                                         'platform_tls.py', 'mac_desktop_tls.py', 'distribution.py', 'README.md',
                                         'blue-acceptance-template.json'))
    for p in result:
        validate_runtime_input(p)
    return sorted(set(result))


def verified_download(url, target, expected):
    urlretrieve(url, target)
    if sha256(target.read_bytes()).hexdigest() != expected:
        raise ValueError('Downloaded tool hash mismatch: ' + url)


def payload_children(stage):
    """One boundary for both manifest hashing and PyInstaller data collection."""
    return [p for p in sorted(stage.iterdir()) if p.name not in ('inno', 'innosetup.exe', 'build-manifest.json')]


def resource_manifest(stage):
    files = [p for child in payload_children(stage)
             for p in (child.rglob('*') if child.is_dir() else [child]) if p.is_file()]
    return {'schema': 'arcade-desktop-resources/1', 'version': VERSION,
            'files': {p.relative_to(stage).as_posix(): sha256(p.read_bytes()).hexdigest() for p in sorted(files)}}


def native_runtime_dlls():
    """Micromamba venvs keep CPython extension dependencies in Library/bin.

    PyInstaller's non-Conda venv detection does not automatically collect them.
    Official python.org environments use the ordinary PyInstaller hooks instead.
    """
    library = Path(sys.base_prefix) / 'Library/bin'
    if sys.platform != 'win32' or not library.is_dir():
        return []
    patterns = ('liblzma.dll', 'libbz2.dll', 'libcrypto-3*.dll', 'libssl-3*.dll',
                'sqlite3.dll', 'ffi.dll', 'tk86t.dll', 'tcl86t.dll')
    files = [p for pattern in patterns for p in library.glob(pattern)]
    if len(files) != len(patterns):
        raise ValueError('Micromamba runtime dependency set is incomplete or ambiguous.')
    return files


def inno_tool(stage, supplied):
    if supplied:
        compiler = Path(supplied)
    else:
        installer = stage / 'innosetup.exe'
        verified_download('https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe', installer, INNO_INSTALLER_SHA256)
        portable = stage / 'inno'
        subprocess.run([str(installer), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/PORTABLE=1', '/CURRENTUSER', '/DIR=' + str(portable)], check=True)
        compiler = portable / 'ISCC.exe'
    if sha256(compiler.read_bytes()).hexdigest() != INNO_COMPILER_SHA256:
        raise ValueError('Inno compiler does not match pinned 7.1.1 bytes')
    return compiler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--inno', type=Path)
    parser.add_argument('--mkcert', type=Path)
    parser.add_argument('--mkcert-license', type=Path)
    args = parser.parse_args()
    check_sources(REPO)
    if sys.prefix == sys.base_prefix:
        raise ValueError('Build in an isolated venv; no global package mutation is supported.')
    if importlib.metadata.version('pyinstaller') != PYINSTALLER:
        raise ValueError('Use pinned PyInstaller ' + PYINSTALLER)
    if sys.platform not in ('win32', 'darwin'):
        raise ValueError('Build on a native Windows or macOS runner.')
    output = args.output.resolve()
    if output == REPO.parent or REPO.parent in output.parents:
        raise ValueError('Choose an output directory outside the repository.')
    output.mkdir(parents=True, exist_ok=False)
    stage = output / 'stage'
    stage.mkdir()
    files = runtime_files()
    source_hashes = {p.relative_to(REPO).as_posix(): sha256(p.read_bytes()).hexdigest() for p in files}
    for p in files:
        destination = stage / p.relative_to(REPO)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, destination)
        if sha256(destination.read_bytes()).hexdigest() != source_hashes[p.relative_to(REPO).as_posix()]:
            raise ValueError('Runtime input changed during staging: ' + str(p))
    provenance = {'schema': 'arcade-desktop-build/1', 'version': VERSION, 'python': sys.version,
                  'icon_source_sha256': icon_hashes(REPO),
                  'platform': sysconfig.get_platform(), 'pyinstaller': PYINSTALLER,
                  'pyinstaller_source': 'https://pypi.org/project/pyinstaller/6.22.0/',
                  'pyinstaller_license': 'GPL-2.0-or-later with bootloader exception',
                  'python_license': 'PSF License; bundled Tcl/Tk retain their installed license texts',
                  'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip(),
                  'build_inputs': {p.relative_to(REPO).as_posix(): sha256(p.read_bytes()).hexdigest()
                                   for p in (ROOT / 'build.py', ROOT / 'installer.iss', ROOT / 'INSTALL-NOTES.txt', REPO / 'README.md')},
                  'runtime_source': source_hashes,
                  'model_payload': 'excluded; Ollama and model installed separately'}
    licenses = stage / 'licenses'
    licenses.mkdir()
    # Preserve actual dependency distribution licenses, including the freezing tool.
    for dist in importlib.metadata.distributions():
        for entry in dist.files or []:
            if 'license' in str(entry).lower() and Path(dist.locate_file(entry)).is_file():
                dest = licenses / (dist.metadata['Name'] + '-' + Path(entry).name)
                shutil.copyfile(dist.locate_file(entry), dest)
    python_license = Path(sys.base_prefix) / 'LICENSE.txt'
    if python_license.is_file():
        shutil.copyfile(python_license, licenses / 'Python-LICENSE.txt')
    runtime_dlls = native_runtime_dlls()
    if runtime_dlls:
        provenance['native_runtime_dlls'] = {p.name: sha256(p.read_bytes()).hexdigest() for p in runtime_dlls}
        # Conda metadata records exact runtime package URLs, versions, hashes and license.
        metadata = Path(sys.base_prefix) / 'conda-meta'
        for record in metadata.glob('*.json'):
            data = json.loads(record.read_bytes())
            if data.get('name') in ('python', 'tk', 'openssl', 'sqlite', 'libsqlite', 'libffi', 'bzip2', 'xz', 'liblzma'):
                shutil.copyfile(record, licenses / ('runtime-' + record.name))
                cache = Path(data.get('extracted_package_dir', ''))
                if not cache.is_dir():
                    cache = Path(sys.base_prefix).parents[1] / 'pkgs' / record.stem
                if (cache / 'info/licenses').is_dir():
                    shutil.copytree(cache / 'info/licenses', licenses / (record.stem + '-licenses'))
    arch = platform.machine().lower()
    compiler = None
    if sys.platform == 'win32':
        arch, machine, bits, allowed = windows_target(sysconfig.get_platform())
        if struct.calcsize('P') * 8 != bits:
            raise ValueError('Python runtime does not match target pointer width')
        helper = stage / 'desktop-station/mkcert.exe'
        mkarch, expected = WINDOWS[sysconfig.get_platform()]
        helper_url = f'https://github.com/FiloSottile/mkcert/releases/download/v1.4.4/mkcert-v1.4.4-windows-{mkarch}.exe'
        if args.mkcert:
            shutil.copyfile(args.mkcert, helper)
            if sha256(helper.read_bytes()).hexdigest() != expected:
                raise ValueError('Cached mkcert hash mismatch')
        else:
            verified_download(helper_url, helper, expected)
        helper_provenance = {'version': '1.4.4', 'url': helper_url, 'sha256': expected}
        if pe_machine(helper) != machine:
            raise ValueError('HTTPS helper PE architecture mismatch')
        license_url = 'https://raw.githubusercontent.com/FiloSottile/mkcert/v1.4.4/LICENSE'
        if args.mkcert_license:
            shutil.copyfile(args.mkcert_license, licenses / 'mkcert-LICENSE.txt')
        else:
            urlretrieve(license_url, licenses / 'mkcert-LICENSE.txt')
        compiler = inno_tool(stage, args.inno)
        helper_provenance['license_url'] = license_url
        provenance.update(architecture=arch, pointer_bits=bits, mkcert=helper_provenance,
                          inno={'version': INNO, 'installer_sha256': INNO_INSTALLER_SHA256, 'compiler_sha256': INNO_COMPILER_SHA256,
                                'source': 'https://github.com/jrsoftware/issrc/releases/tag/is-7_1_1', 'license': 'Inno Setup License'})
        inno_license = compiler.parent / 'License.txt'
        if inno_license.is_file():
            shutil.copyfile(inno_license, licenses / 'Inno-Setup-LICENSE.txt')
    else:
        arch = 'arm64' if arch == 'arm64' else 'x64'
    (stage / 'provenance.json').write_text(json.dumps(provenance, indent=2), encoding='utf-8')
    manifest = resource_manifest(stage)
    (stage / 'build-manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    check_asset_dir(stage / 'desktop-station/assets', REPO)
    # Keep real web module paths/bytes: evidence code reads __file__ and freezes source.
    # Exclude these modules from PYZ; Python's normal source loader uses bundled WEB.
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--windowed', '--onedir', '--noupx',
               '--name', NAME, '--distpath', str(output / 'dist'), '--workpath', str(output / 'work'),
               '--specpath', str(output), '--paths', str(stage / 'desktop-station'),
               '--icon', str(stage / 'desktop-station/assets' / ('arcade.ico' if sys.platform == 'win32' else 'arcade.icns'))]
    local_modules = {p.stem for p in (stage / 'web-station').glob('*.py')}
    for module in sorted(local_modules):
        command += ['--exclude-module', module]
    imports = set()
    for p in (stage / 'web-station').glob('*.py'):
        for node in ast.walk(ast.parse(p.read_bytes())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module] if isinstance(node, ast.ImportFrom) and node.module else []
            for name in names:
                if name.split('.')[0] in sys.stdlib_module_names:
                    imports.add(name)
    for name in sorted(imports):
        command += ['--hidden-import', name]
    for child in [*payload_children(stage), stage / 'build-manifest.json']:
        command += ['--add-data', str(child) + ':' + (child.name if child.is_dir() else '.')]
    if sys.platform == 'darwin':
        if importlib.metadata.version('truststore') != '0.10.5':
            raise ValueError('Mac packaging requires truststore==0.10.5')
        command += ['--osx-bundle-identifier', 'org.arcade.local-experiment',
                    '--hidden-import', 'truststore', '--copy-metadata', 'truststore']
    for dll in runtime_dlls:
        command += ['--add-binary', str(dll) + ':.']
    subprocess.run([*command, str(stage / 'desktop-station/launcher.py')], cwd=stage, check=True)
    bundle = output / 'dist' / NAME
    if compiler:
        if pe_machine(bundle / (NAME + '.exe')) != machine:
            raise ValueError('Frozen executable PE architecture mismatch')
        (bundle / 'install.lock').touch()
        subprocess.run([str(compiler), '/DBundle=' + str(bundle), '/DOutput=' + str(output), '/DArch=' + arch,
                        '/DAllowedArch=' + allowed, '/DAppIcon=' + str(stage / 'desktop-station/assets/arcade.ico'),
                        '/DGuide=' + str(ROOT / 'INSTALL-NOTES.txt'), str(ROOT / 'installer.iss')], check=True)
    else:
        share = output / 'dmg-content'
        share.mkdir()
        subprocess.run(['ditto', str(output / 'dist' / (NAME + '.app')), str(share / (NAME + '.app'))], check=True)
        shutil.copyfile(ROOT / 'INSTALL-NOTES.txt', share / 'START-HERE.txt')
        subprocess.run(['hdiutil', 'create', '-volname', NAME, '-srcfolder', str(share), '-ov', '-format', 'UDZO',
                        str(output / f'ARCADE-Local-Experiment-macos-{arch}.dmg')], check=True)
    for artifact in [*output.glob('*-setup.exe'), *output.glob('*.dmg')]:
        artifact.with_suffix(artifact.suffix + '.sha256').write_text(sha256(artifact.read_bytes()).hexdigest() + '  ' + artifact.name + '\n', encoding='ascii')
    shutil.copyfile(stage / 'provenance.json', output / 'provenance.json')
    subprocess.run([sys.executable, '-m', 'pip', 'inspect'], stdout=(output / 'dependencies.json').open('w', encoding='utf-8'), check=True)
    print('Native artifacts:', output)


if __name__ == '__main__':
    main()
