"""Build the evidence-only launcher from this directory."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
from urllib.request import urlretrieve

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
sys.path.insert(0, str(REPO / 'tools'))
from check_packaging_branding import check_sources, provenance
WINDOWS = {
    'win-arm64': ('arm64', '793747256c562622d40127c8080df26add2fb44c50906ce9db63b42a5280582e'),
    'win-amd64': ('amd64', 'd2660b50a9ed59eada480750561c96abc2ed4c9a38c6a24d93e30e0977631398'),
}


def main():
    check_sources(REPO)
    output = Path(sys.argv[1]).resolve()
    output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory() as directory:
        stage = Path(directory)
        for name in ('local_launcher.py', 'cloud_members.py', 'mac_pilot_tls.py',
                     'evidence_station.py', 'index.html', 'app.js', 'style.css'):
            shutil.copy2(ROOT / name, stage / name)
        data = ['index.html', 'app.js', 'style.css']
        if sys.platform == 'win32':
            arch, expected = WINDOWS[sysconfig.get_platform()]
            helper = stage / 'mkcert.exe'
            urlretrieve(f'https://github.com/FiloSottile/mkcert/releases/download/v1.4.4/mkcert-v1.4.4-windows-{arch}.exe', helper)
            if hashlib.sha256(helper.read_bytes()).hexdigest() != expected:
                raise ValueError('mkcert does not match the pinned digest.')
            urlretrieve('https://raw.githubusercontent.com/FiloSottile/mkcert/v1.4.4/LICENSE', stage / 'mkcert-LICENSE.txt')
            data.extend(['mkcert.exe', 'mkcert-LICENSE.txt'])
        cmd = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--windowed', '--onedir',
               '--name', 'ARCADE Evidence Review', '--distpath', str(output / 'dist'),
               '--workpath', str(output / 'work'), '--specpath', str(output),
               '--icon', str(REPO / 'team-station/assets' / ('arcade.icns' if sys.platform == 'darwin' else 'arcade.ico'))]
        for item in data:
            cmd += ['--add-data', f'{stage / item}:.']
        subprocess.run([*cmd, str(stage / 'local_launcher.py')], cwd=stage, check=True)
        record = {'schema': 'arcade-packaging-provenance/1', **provenance(REPO),
                  'build_script_sha256': hashlib.sha256((ROOT / 'build.py').read_bytes()).hexdigest()}
        (output / 'provenance.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
