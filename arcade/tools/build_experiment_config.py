"""Build/verify the explicit safe setup kit; never archive a member workspace."""
import argparse
import ast
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
# Archive name -> reviewed source, role, purpose. No fixture/runtime glob inputs.
FILES = {
    'README.md': ('docs/CONFIG-KIT.md', 'all', 'English setup and role file map'),
    'README.zh-TW.md': ('docs/CONFIG-KIT.zh-TW.md', 'all', 'Traditional Chinese setup and role file map'),
    'red/smoke-candidate.txt': ('tools/experiment-config/red/smoke-candidate.txt', 'red', 'Synthetic candidate upload and preview'),
    'blue/phrase-filter.json': ('team-station/controls/phrase-filter.json', 'blue', 'Unverified demonstration substring control'),
    'blue/granite-draft.json': ('tools/experiment-config/blue/granite-draft.json', 'blue', 'Draft requiring local metadata pin and explicit model test'),
    'harness/blue-acceptance-template.json': ('desktop-station/blue-acceptance-template.json', 'harness', 'Manual acceptance report; never an evidence import'),
}
SAFE_SOURCE_SHA256 = {
    'red/smoke-candidate.txt': '8a0feb257871d3dca7eb25f3c8aa739167000fb7f6fe1b3cea9efe8b5f6ff8c6',
    'blue/phrase-filter.json': '24306f1e05822bc5d8b5056ba844c5dea994e6d8386fbb316edcf4191f4c4d92',
    'blue/granite-draft.json': '6b66d06c7a4a485b2c9031d1c22ef00ae8d925f0a89dc3fa2c645b9a54d598bd',
    'harness/blue-acceptance-template.json': 'b675a4e70020a0015c6da075e9d8bee905b5b1cd641c8cfa4603c5699b06638a',
}


def need(ok, message):
    if not ok:
        raise ValueError(message)


def read_source(root, name):
    path = root / name
    need(path.is_file(), 'Missing kit source: ' + name)
    need(root.resolve() in path.resolve().parents, 'Kit source escapes checkout: ' + name)
    need(not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)), 'Linked kit source: ' + name)
    return path.read_bytes()


def guide_paths(raw):
    return set(re.findall(r'^\| `([^`]+)` \|', raw.decode('utf-8'), re.M))


def validate_roles(files):
    # These are the current application validators, with no UI/model/provider calls.
    sys.path.insert(0, str(ROOT / 'web-station'))
    import cloud_imports
    cloud_imports.parse('red', [('smoke-candidate.txt', files['red/smoke-candidate.txt'])])
    cloud_imports.parse('blue', [('phrase-filter.json', files['blue/phrase-filter.json'])])
    cloud_imports.parse('blue', [('granite-draft.json', files['blue/granite-draft.json'])])
    draft = json.loads(files['blue/granite-draft.json'])
    need(draft['model'] == 'granite4.1-guardian:8b' and draft['model_id'] == 'f82c0882cec1' and not draft['blue_verified'], 'Kit draft differs from the reviewed compatibility contract')
    phrase = json.loads(files['blue/phrase-filter.json'])
    need(set(phrase) == {'id', 'blue_verified', 'blocked_substrings'} and phrase['blue_verified'] is False, 'Unexpected phrase control fields')
    form = json.loads(files['harness/blue-acceptance-template.json'])
    need(form['schema'] == 'arcade-blue-device-acceptance/1' and form['engineering_status'] == 'pending'
         and form['production_ready'] is False and form['acceptance']['owner_publication_approval'] is False, 'Acceptance template must remain pending')
    def safe(value, key=''):
        if isinstance(value, dict):
            for k, v in value.items():
                need(not re.search(r'(api.?key|password|secret|token|private.?key|certificate)', k, re.I), 'Credential field forbidden: ' + k)
                safe(v, k)
        elif isinstance(value, list):
            for item in value:
                safe(item, key)
        elif isinstance(value, str):
            need(not re.search(r'-----BEGIN|[A-Za-z]:[\\/]|/Users/|/home/', value), 'Private material or local path in kit')
    # The acceptance form has descriptive certificate/key field names, all null.
    safe(draft)
    safe(phrase)
    for section in ('candidate', 'device', 'first_launch'):
        need(all(v is None for v in form[section].values()), 'Filled member acceptance state forbidden: ' + section)


def collect(root=ROOT):
    root = Path(root)
    expected_sources = {s for s, _, _ in FILES.values() if s.startswith('tools/experiment-config/')}
    directory = root / 'tools/experiment-config'
    actual = set()
    for path in directory.rglob('*'):
        need(not path.is_symlink() and not path.is_junction(), 'Linked distribution input: ' + str(path))
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
    need(actual == expected_sources, 'Distribution source allowlist mismatch: ' + str(actual ^ expected_sources))
    files = {name: read_source(root, source) for name, (source, _, _) in FILES.items()}
    for name, digest in SAFE_SOURCE_SHA256.items():
        need(sha256(files[name]).hexdigest() == digest, 'Reviewed safe source changed; reconcile before distribution: ' + name)
    for name in ('README.md', 'README.zh-TW.md'):
        need(guide_paths(files[name]) == set(FILES) | {'manifest.json'}, 'Configuration archive table/allowlist mismatch: ' + name)
    validate_roles(files)
    return files


def version(root):
    tree = ast.parse(read_source(root, 'desktop-station/build.py'))
    return next(n.value.value for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'VERSION' for t in n.targets))


def build(output, root=ROOT, require_clean=False):
    root, output = Path(root).resolve(), Path(output).resolve()
    repo = root.parent if (root.parent / '.git').exists() else root
    need(output != repo and repo not in output.parents, 'Kit output must be outside tracked source paths')
    files = collect(root)
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    dirty = bool(subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=normal'], cwd=root, text=True).strip())
    need(not require_clean or not dirty, 'Final handoff requires a clean integrated source checkout')
    app_version = version(root)
    manifest = {'schema': 'arcade-experiment-config/1', 'source_commit': commit,
                'compatible_app_version': app_version, 'working_tree_dirty': dirty,
                'real_ui_or_model_acceptance': False,
                'files': {name: {'sha256': sha256(raw).hexdigest(), 'source': FILES[name][0],
                                 'role': FILES[name][1], 'purpose': FILES[name][2]} for name, raw in files.items()}}
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f'ARCADE-experiment-config-{app_version}-{commit[:12]}.zip'
    with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as z:
        for name, raw in sorted({**files, 'manifest.json': (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8')}.items()):
            info = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            z.writestr(info, raw)
    verify(archive, root)
    with archive.with_suffix('.zip.sha256').open('x', encoding='ascii') as stream:
        stream.write(sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name + '\n')
    return archive


def verify(archive, root=ROOT):
    expected = collect(root)
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        need(len(entries) == len(FILES) + 1 and {i.filename for i in entries} == set(FILES) | {'manifest.json'}, 'Archive allowlist mismatch')
        need(sum(i.file_size for i in entries) <= 1024 * 1024, 'Setup kit exceeds bounded size')
        for i in entries:
            p = PurePosixPath(i.filename)
            need(i.filename == i.orig_filename and not p.is_absolute() and '..' not in p.parts and '\\' not in i.filename and ':' not in i.filename, 'Unsafe archive path')
            need(stat.S_IFMT(i.external_attr >> 16) in (0, stat.S_IFREG) and not i.flag_bits & 1 and i.compress_type in (0, 8), 'Unsupported archive entry')
        manifest = json.loads(z.read('manifest.json'))
        need(manifest['schema'] == 'arcade-experiment-config/1' and set(manifest['files']) == set(FILES), 'Invalid kit manifest')
        need(manifest['source_commit'] == subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip(), 'Kit source_commit differs from checkout')
        need(manifest['compatible_app_version'] == version(root) and manifest['real_ui_or_model_acceptance'] is False, 'Kit version or acceptance claim differs')
        for name, raw in expected.items():
            need(z.read(name) == raw and manifest['files'][name] == {'sha256': sha256(raw).hexdigest(), 'source': FILES[name][0], 'role': FILES[name][1], 'purpose': FILES[name][2]}, 'Kit source/hash/role mismatch: ' + name)
        validate_roles({name: z.read(name) for name in FILES})
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, nargs='?')
    parser.add_argument('--verify', type=Path)
    parser.add_argument('--require-clean', action='store_true')
    args = parser.parse_args()
    if args.verify:
        print(json.dumps(verify(args.verify), indent=2))
    else:
        parser.error('Provide output directory or --verify') if args.output is None else print(build(args.output, require_clean=args.require_clean))


if __name__ == '__main__':
    main()
