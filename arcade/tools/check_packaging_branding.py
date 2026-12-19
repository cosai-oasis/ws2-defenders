"""Fail closed on source/staged artwork and produced native icon resources.

Requires Pillow for decoded source-frame checks. PE checks use pefile (installed
by PyInstaller on Windows). Neither package is added to the shipped runtime.
"""
import argparse
import ast
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import re
import struct
import subprocess

ROOT = Path(__file__).resolve().parents[1]
FREEZERS = ('desktop-station/build.py', 'evidence-pilot/build.py', 'team-station/tools/build_desktop.py')
# Retained artwork, not regenerated/resampled by the build.
ICON_HASHES = {
    'arcade.ico': '4d9ca8d5199a144505bae582d8cf0dad1b7fa1f3d6ac100e15b13ec8c3b23d06',
    'arcade.icns': 'd9bfdf4d233141871928cb054ebdc5ffbe7f81769d3e619c216e25f5854b2c18',
}
SKIP = {'.git', '.wts', 'node_modules', '__pycache__', '.venv', 'venv', 'dist', 'work', 'tests'}


def need(ok, message):
    if not ok:
        raise ValueError(message)


def regular(path):
    path = Path(path)
    need(path.is_file() and not path.is_symlink(), 'Missing or unsafe branding input: ' + str(path))
    need(not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)), 'Linked branding input: ' + str(path))
    return path.read_bytes()


def icon_hashes(root=ROOT):
    return {name: sha256(regular(Path(root) / 'team-station/assets' / name)).hexdigest() for name in ICON_HASHES}


def check_asset_dir(directory, root=ROOT):
    for name, digest in ICON_HASHES.items():
        canonical = regular(Path(root) / 'team-station/assets' / name)
        need(sha256(canonical).hexdigest() == digest, 'Canonical artwork changed: ' + name)
        need(regular(Path(directory) / name) == canonical, 'Staged artwork mismatch: ' + str(Path(directory) / name))


def check_sources(root=ROOT):
    from PIL import Image
    root = Path(root)
    for directory in ('team-station/assets', 'desktop-station/assets', 'team-station/desktop-shell/assets'):
        check_asset_dir(root / directory, root)
    with Image.open(root / 'team-station/assets/arcade.ico') as ico:
        for size in (32, 64):
            website = root / f'web-station/assets/arcade-{size}.png'
            need(regular(website) == regular(root / f'team-station/assets/arcade-{size}.png'), 'Website PNG differs: ' + str(size))
            with Image.open(website) as png:
                need(png.size == (size, size) and ico.ico.getimage((size, size)).convert('RGBA').tobytes() == png.convert('RGBA').tobytes(), 'ICO/website pixel mismatch: ' + str(size))
    with Image.open(root / 'team-station/assets/arcade.icns') as icns:
        for frame in icns.info['sizes']:
            size = frame[0] * frame[2]
            with Image.open(root / f'team-station/assets/arcade-{size}.png') as png:
                need(icns.icns.getimage(frame).convert('RGBA').tobytes() == png.convert('RGBA').tobytes(), 'ICNS native-frame mismatch: ' + str(size))
    discovered = set()
    candidates = []
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in SKIP and not (Path(directory) / d).is_junction() and not (Path(directory) / d).is_symlink()]
        candidates.extend(Path(directory) / n for n in names)
    for path in candidates:
        rel = path.relative_to(root)
        if set(rel.parts) & SKIP or not path.is_file() or path.suffix not in ('.py', '.spec', '.sh', '.ps1', '.mjs', '.yml', '.yaml'):
            continue
        text = path.read_text(encoding='utf-8')
        if rel.as_posix() == 'tools/check_packaging_branding.py':
            continue
        if path.suffix in ('.yml', '.yaml'):
            need(not re.search(r'(?:-m\s+(?:PyInstaller|nuitka)|(?:^|\n)\s*(?:pyinstaller|nuitka)\s)', text, re.I), 'Unreviewed inline workflow freezer: ' + rel.as_posix())
            continue
        executable_text = re.sub(r'from PyInstaller\.archive\.readers import CArchiveReader', '', text)
        if path.suffix == '.spec' or re.search(r'\b(?:PyInstaller|pyinstaller|nuitka|Nuitka|cx_Freeze|py2exe|py2app|briefcase)\b', executable_text):
            need(rel.as_posix() in FREEZERS, 'Unreviewed freezer entry: ' + rel.as_posix())
            discovered.add(rel.as_posix())
            tree = ast.parse(text)
            strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            need('--icon' in strings and 'check_sources' in text, 'Missing guarded explicit icon: ' + rel.as_posix())
            need(not any(v in ('NONE', 'icon=NONE', '--icon=NONE') for v in strings), 'Default icon forbidden: ' + rel.as_posix())
    need(discovered == set(FREEZERS), 'Missing supported freezer route: ' + str(set(FREEZERS) - discovered))
    return {'icon_source_sha256': icon_hashes(root), 'freezers': sorted(discovered)}


def provenance(root=ROOT):
    return {'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip(),
            'icon_source_sha256': icon_hashes(root)}


def ico_frames(raw):
    reserved, kind, count = struct.unpack_from('<HHH', raw)
    need(reserved == 0 and kind == 1 and count > 0, 'Invalid canonical ICO')
    return [(raw[6 + i * 16:6 + i * 16 + 12], raw[offset:offset + length])
            for i in range(count)
            for length, offset in [struct.unpack_from('<II', raw, 6 + i * 16 + 8)]]


def check_pe(path, root=ROOT):
    import pefile
    expected = ico_frames(regular(Path(root) / 'team-station/assets/arcade.ico'))
    pe = pefile.PE(str(path))
    try:
        icons, groups = {}, []
        for kind in getattr(pe, 'DIRECTORY_ENTRY_RESOURCE', ()).entries if hasattr(pe, 'DIRECTORY_ENTRY_RESOURCE') else []:
            if kind.id not in (3, 14):
                continue
            for entry in kind.directory.entries:
                for language in entry.directory.entries:
                    d = language.data.struct
                    raw = pe.get_data(d.OffsetToData, d.Size)
                    if kind.id == 3:
                        icons[(entry.id, language.id)] = raw
                    else:
                        groups.append((raw, language.id))
        matched = False
        for raw, lang in groups:
            if len(raw) < 6:
                continue
            reserved, kind, count = struct.unpack_from('<HHH', raw)
            if reserved or kind != 1 or count != len(expected) or len(raw) != 6 + count * 14:
                continue
            actual = []
            for i in range(count):
                header = raw[6 + i * 14:6 + i * 14 + 12]
                resource_id = struct.unpack_from('<H', raw, 6 + i * 14 + 12)[0]
                actual.append((header, icons.get((resource_id, lang))))
            if actual == expected:
                matched = True
        need(matched, 'PE icon group differs from canonical ICO: ' + str(path))
        return {'file': str(path), 'sha256': sha256(Path(path).read_bytes()).hexdigest(), 'canonical_icon_group': True}
    finally:
        pe.close()


def check_app(path, root=ROOT):
    path = Path(path)
    info = plistlib.loads(regular(path / 'Contents/Info.plist'))
    name = info.get('CFBundleIconFile')
    need(isinstance(name, str) and name and Path(name).name == name and '/' not in name and '\\' not in name, 'Invalid CFBundleIconFile')
    if not name.endswith('.icns'):
        name += '.icns'
    raw = regular(path / 'Contents/Resources' / name)
    need(raw == regular(Path(root) / 'team-station/assets/arcade.icns'), 'App ICNS differs from canonical artwork')
    return {'app': str(path), 'CFBundleIconFile': name, 'icns_sha256': sha256(raw).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--pe', type=Path, action='append', default=[])
    parser.add_argument('--app', type=Path, action='append', default=[])
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    result = {**check_sources(args.root), **provenance(args.root),
              'pe': [check_pe(p, args.root) for p in args.pe], 'apps': [check_app(p, args.root) for p in args.app]}
    encoded = json.dumps(result, indent=2) + '\n'
    if args.report:
        with args.report.open('x', encoding='utf-8') as stream:
            stream.write(encoded)
    print(encoded)


if __name__ == '__main__':
    main()
