"""Assemble only the public team files. Never package station state or a run profile."""
import hashlib
import json
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from argparse import ArgumentParser
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent / 'tools'))
from check_packaging_branding import check_sources, check_asset_dir
FILES = """README.md START-HERE.html Start-OpenWebUI.ps1 Stop-OpenWebUI.ps1 Initialize.ps1
compose.yaml control.json VERSION.json gateway.py experiment.py collect_results.py
team_setup.py check_environment.py keyword_preview.py duke-option/compose.yaml duke-option/duke_check.py""".split()
FILES += "arcade_app.py app_operations.py station.py setup_assistant.py team_dashboard.py dashboard-template.html catalog/tools.json DESKTOP-GUIDE.md MAC-ACCEPTANCE.md tools/build_desktop.py tools/build_release.py".split()
FILES += "vm_station.py compose.vm.yaml VM-GUIDE.md".split()
FILES += ["TEAM-ACCESS.md"]
FILES += ["duke_client.py", "VM-READINESS.html", "VM-READINESS.md"]
FILES += ["cases.py", "ui_messages.py", "desktop_bridge.py", "SINGLE-WINDOW.md", "tools/build_shell.mjs"]


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ('src', 'href') and value and not value.startswith(('#', 'https://', 'http://')):
                self.targets.append(value)


def release(output):
    check_sources(ROOT.parent)
    check_asset_dir(ROOT / 'assets', ROOT.parent)
    files = {name: (ROOT / name).read_bytes() for name in FILES}
    for pattern in ('catalog/cases.json', 'controls/*.json', 'cases/**/*.txt', 'cases/**/reference/*.json', 'assets/arcade*', 'desktop-shell/*.cjs', 'desktop-shell/*.js', 'desktop-shell/*.json', 'desktop-shell/*.html', 'desktop-shell/*.css', 'desktop-shell/assets/*', 'docs/*.html', 'docs/*.md', 'docs/images/*.jpg', 'docs/architecture/*.svg',
                    'docs/architecture/index.html', 'templates/*.example.*', 'handoff-templates/*.example.*',
                    'corpus/clean/refund-policy.txt', 'corpus/poison/refund-policy.txt', 'corpus/poison/refund-update.txt'):
        for path in ROOT.glob(pattern):
            files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    for name, data in files.items():
        if name.endswith('.html'):
            links = Links()
            links.feed(data.decode('utf8'))
            for target in links.targets:
                dest = (ROOT / name).parent / target.split('#')[0]
                if dest.resolve().relative_to(ROOT).as_posix() not in files:
                    raise ValueError(f'Missing packaged link: {name} -> {target}')
    manifest = {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}
    files['PACKAGE-SHA256.json'] = json.dumps(manifest, indent=2).encode()
    with zipfile.ZipFile(output, 'x', zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            archive.writestr('team-station/' + name, data)
    with zipfile.ZipFile(output) as archive:
        assert all(archive.read('team-station/' + n) == d for n, d in files.items())
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix('.zip.sha256').write_text(digest + '  ' + output.name + '\n', 'ascii')
    print(f'{len(files)} entries, SHA-256 {digest}')


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('output', type=Path)
    release(parser.parse_args().output)
