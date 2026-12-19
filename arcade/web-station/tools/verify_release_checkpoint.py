"""Read-only offline check of one private, stopped or immutable generation.

The caller retains the trusted manifest hash and expected identities separately.
This detects inconsistency, not a hostile concurrent writer or application/Job state.
The whole directory and its parents must remain stable throughout verification.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata


METADATA = {'checkpoint-manifest.json', 'COMPLETE'}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def safe_stat(path):
    info = path.lstat()
    require(not stat.S_ISLNK(info.st_mode) and not
            getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            'Links or reparse points are unsupported.')
    return info


def file_hash(path, *, contents=False):
    before = safe_stat(path)
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1,
            'Expected a private regular file.')
    value = hashlib.sha256()
    saved = []
    with path.open('rb') as stream:
        opened = identity(os.fstat(stream.fileno()))
        # Windows lstat/fstat may disagree on ctime after copy; compare it within each API.
        require(opened[:5] == identity(before)[:5], 'File changed during verification.')
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
            if contents:
                saved.append(block)
        require(identity(os.fstat(stream.fileno())) == opened, 'File changed during verification.')
    require(identity(safe_stat(path)) == identity(before), 'File changed during verification.')
    return value.hexdigest(), before.st_size, identity(before), b''.join(saved)


def portable_path(name):
    require(type(name) is str and name and '\\' not in name, 'Unsafe path.')
    parts = name.split('/')
    for part in parts:
        require(part not in ('', '.', '..') and part == part.rstrip(' .') and
                not any(ord(c) < 32 or c in '<>:"|?*' for c in part), 'Unsafe path.')
        require(not re.fullmatch(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]',
                                 part.split('.')[0].rstrip(' '), re.IGNORECASE), 'Nonportable path.')
    return '/'.join(unicodedata.normalize('NFC', p).casefold() for p in parts)


def inventory(root):
    files, aliases = set(), set()

    def visit(folder, prefix=''):
        with os.scandir(folder) as entries:
            for entry in entries:
                name = prefix + entry.name
                alias = portable_path(name)
                require(alias not in aliases, 'Duplicate portable path.')
                aliases.add(alias)
                info = safe_stat(Path(entry.path))
                if stat.S_ISDIR(info.st_mode):
                    visit(Path(entry.path), name + '/')
                else:
                    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'Unsafe entry.')
                    files.add(name)
    visit(root)
    return files


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'Duplicate JSON key.')
        result[key] = value
    return result


def reject_constant(_):
    raise ValueError('Nonfinite JSON is unsupported.')


def verify(checkpoint, manifest_sha256, source_sha, generation_id):
    require(re.fullmatch(r'[0-9a-fA-F]{64}', manifest_sha256), 'Expected a SHA-256 anchor.')
    manifest_sha256 = manifest_sha256.lower()
    require(re.fullmatch(r'[0-9a-f]{40}', source_sha), 'Expected a full lowercase source SHA.')
    require(generation_id and all(c.isprintable() for c in generation_id), 'Expected a generation ID.')
    root = Path(os.path.abspath(checkpoint))
    for parent in (*reversed(root.parents), root):
        require(stat.S_ISDIR(safe_stat(parent).st_mode), 'Expected a stable directory.')
    root_id = identity(safe_stat(root))
    anchor = file_hash(root / 'checkpoint-manifest.json', contents=True)
    require(anchor[0] == manifest_sha256, 'Manifest anchor mismatch.')
    complete = file_hash(root / 'COMPLETE', contents=True)
    require(complete[3] == (manifest_sha256 + '\n').encode('ascii'), 'Incomplete generation.')
    manifest = json.loads(anchor[3].decode('utf-8'), object_pairs_hook=unique_pairs,
                          parse_constant=reject_constant)
    require(type(manifest) is dict and set(manifest) ==
            {'schema', 'source_sha', 'generation_id', 'files'}, 'Invalid manifest fields.')
    require(manifest['schema'] == 'arcade-dcc-checkpoint/1', 'Unsupported manifest schema.')
    require(manifest['source_sha'] == source_sha and manifest['generation_id'] == generation_id,
            'Source or generation mismatch.')
    require(type(manifest['files']) is list and manifest['files'], 'Expected a nonempty file list.')
    expected, aliases = set(), {portable_path(p) for p in METADATA}
    for entry in manifest['files']:
        require(type(entry) is dict and set(entry) == {'path', 'bytes', 'sha256'}, 'Invalid file fields.')
        alias = portable_path(entry['path'])
        require(alias not in aliases, 'Duplicate or reserved path.')
        aliases.add(alias)
        expected.add(entry['path'])
        require(type(entry['bytes']) is int and entry['bytes'] >= 0 and
                type(entry['sha256']) is str and re.fullmatch(r'[0-9a-f]{64}', entry['sha256']),
                'Invalid file length or hash.')
    require(inventory(root) == expected | METADATA, 'File set mismatch.')
    for entry in manifest['files']:
        actual = file_hash(root / entry['path'])
        require(actual[:2] == (entry['sha256'], entry['bytes']), 'File length or hash mismatch.')
    require(inventory(root) == expected | METADATA, 'File set changed.')
    require(file_hash(root / 'checkpoint-manifest.json', contents=True) == anchor and
            file_hash(root / 'COMPLETE', contents=True) == complete and
            identity(safe_stat(root)) == root_id, 'Anchor identity changed.')
    return len(expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkpoint', required=True)
    parser.add_argument('--manifest-sha256', required=True)
    parser.add_argument('--source-sha', required=True)
    parser.add_argument('--generation-id', required=True)
    args = parser.parse_args()
    try:
        count = verify(args.checkpoint, args.manifest_sha256, args.source_sha, args.generation_id)
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        print('FAIL: checkpoint invalid, incomplete, unreadable or inconsistent.', file=sys.stderr)
        return 1
    print('PASS: checkpoint verified (' + str(count) + ' files).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
