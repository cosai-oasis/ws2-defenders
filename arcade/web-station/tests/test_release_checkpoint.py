"""Run the real, read-only CLI against harmless isolated generations."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOL = Path(__file__).resolve().parents[1] / 'tools' / 'verify_release_checkpoint.py'
SOURCE = '1234567890abcdef1234567890abcdef12345678'
SPEC = importlib.util.spec_from_file_location('checkpoint_verifier', TOOL)
VERIFIER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFIER)


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'generation'
        self.root.mkdir()
        (self.root / 'station').mkdir()
        (self.root / 'station' / 'evidence.json').write_bytes(b'benign synthetic receipt\n')
        self.manifest = {'schema': 'arcade-dcc-checkpoint/1', 'source_sha': SOURCE,
                         'generation_id': 'synthetic-001', 'files': [
            {'path': 'station/evidence.json', 'bytes': len(b'benign synthetic receipt\n'),
             'sha256': hashlib.sha256(b'benign synthetic receipt\n').hexdigest()}]}
        self.seal()

    def tearDown(self):
        self.temp.cleanup()

    def seal(self, raw=None):
        raw = json.dumps(self.manifest).encode() if raw is None else raw
        (self.root / 'checkpoint-manifest.json').write_bytes(raw)
        self.anchor = hashlib.sha256(raw).hexdigest()
        (self.root / 'COMPLETE').write_bytes((self.anchor + '\n').encode())

    def verify(self, success=False, **overrides):
        args = {'checkpoint': str(self.root), 'manifest-sha256': self.anchor,
                'source-sha': SOURCE, 'generation-id': 'synthetic-001', **overrides}
        result = subprocess.run([sys.executable, '-B', str(TOOL),
            *[v for key, value in args.items() for v in ('--' + key, value)]],
            capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        self.assertEqual(result.returncode, 0 if success else 1)
        if success:
            self.assertIn('PASS', result.stdout)
        else:
            self.assertNotIn('Traceback', result.stderr)
        return result

    def test_success_repeated_and_no_writes(self):
        before = {str(p.relative_to(self.root)): (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.root.rglob('*') if p.is_file()}
        self.verify(True)
        self.verify(True)
        after = {str(p.relative_to(self.root)): (p.read_bytes(), p.stat().st_mtime_ns)
                 for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_untrusted_manifest_anchor(self):
        self.verify(**{'manifest-sha256': '0' * 64})

    def test_anchor_replacement_during_check_is_refused(self):
        original = VERIFIER.file_hash

        def replace_after_payload(path, **kwargs):
            result = original(path, **kwargs)
            if path.name == 'evidence.json':
                anchor = self.root / 'checkpoint-manifest.json'
                replacement = self.root / 'replacement'
                replacement.write_bytes(anchor.read_bytes())
                replacement.replace(anchor)
            return result

        with patch.object(VERIFIER, 'file_hash', side_effect=replace_after_payload):
            with self.assertRaisesRegex(ValueError, 'Anchor identity changed'):
                VERIFIER.verify(self.root, self.anchor, SOURCE, 'synthetic-001')

    def test_stopped_generation_copy(self):
        # copytree retains mtimes, while Windows lstat/fstat expose different ctimes.
        os.utime(self.root / 'station/evidence.json', (1_700_000_000, 1_700_000_000))
        copied = Path(self.temp.name) / 'copied'
        shutil.copytree(self.root, copied)
        self.verify(True, checkpoint=str(copied))

    def test_expected_source_and_generation(self):
        self.verify(**{'source-sha': 'f' * 40})
        self.verify(**{'source-sha': 'main'})
        self.verify(**{'generation-id': 'another-generation'})

    def test_missing_file(self):
        (self.root / 'station/evidence.json').unlink()
        self.verify()

    def test_changed_file_and_same_size_tamper(self):
        for raw in (b'changed', b'x' * len(b'benign synthetic receipt\n')):
            with self.subTest(raw=raw):
                (self.root / 'station/evidence.json').write_bytes(raw)
                self.verify()

    def test_complete_exact_bytes(self):
        complete = self.root / 'COMPLETE'
        complete.unlink()
        self.verify()
        for raw in (b'', (self.anchor + '\r\n').encode(),
                    (self.anchor.upper() + '\n').encode(), b'0' * 64 + b'\n'):
            with self.subTest(raw=raw):
                complete.write_bytes(raw)
                self.verify()

    def test_unexpected_file(self):
        (self.root / 'extra').write_bytes(b'synthetic')
        self.verify()

    def test_manifest_shape_and_types(self):
        variants = [[], {}, dict(self.manifest, unexpected=1),
                    dict(self.manifest, schema='unknown'), dict(self.manifest, files=[]),
                    dict(self.manifest, files={}), dict(self.manifest, generation_id=1)]
        for field, value in [('bytes', True), ('bytes', -1), ('sha256', 'bad')]:
            variants.append(dict(self.manifest, files=[dict(self.manifest['files'][0], **{field: value})]))
        for value in variants:
            with self.subTest(value=value):
                self.seal(json.dumps(value).encode())
                self.verify()

    def test_malformed_utf8_json_duplicate_keys_and_nonfinite(self):
        for raw in (b'\xff', b'{', b'{"schema":1,"schema":2}', b'{"bytes":NaN}',
                    json.dumps(self.manifest).replace('"path":', '"path":"other","path":').encode()):
            with self.subTest(raw=raw):
                self.seal(raw)
                self.verify()

    def test_path_escapes_and_portability_aliases(self):
        original = self.manifest['files'][0]
        for name in ('../outside', '/absolute', 'C:/absolute', 'C:relative',
                     'station\\evidence.json', 'station/./evidence.json',
                     'station//evidence.json', 'station/evidence.json.',
                     'station/evidence.json ', 'CON', 'CONIN$', 'CONOUT$.log',
                     'NUL .txt', 'station/a:b', 'station/../outside'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    VERIFIER.portable_path(name)
                self.manifest['files'] = [dict(original, path=name)]
                self.seal()
                self.verify()
        for alias in ('station/evidence.json', 'STATION/EVIDENCE.JSON'):
            self.manifest['files'] = [original, dict(original, path=alias)]
            self.seal()
            self.verify()

    def test_metadata_cannot_be_manifest_payload(self):
        for name in ('COMPLETE', 'checkpoint-manifest.json', 'complete'):
            self.manifest['files'][0]['path'] = name
            self.seal()
            self.verify()

    def check_on_disk_aliases(self, first, second):
        a, b = self.root / first, self.root / second
        a.write_bytes(b'one')
        b.write_bytes(b'one')
        if a.samefile(b):
            self.skipTest('Filesystem aliases these names; distinct on-disk aliases need a case-sensitive filesystem.')
        self.manifest['files'].extend({'path': name, 'bytes': 3,
            'sha256': hashlib.sha256(b'one').hexdigest()} for name in (first, second))
        self.seal()
        with self.assertRaisesRegex(ValueError, 'Duplicate portable path'):
            VERIFIER.inventory(self.root)
        self.verify()

    def test_on_disk_case_aliases(self):
        self.check_on_disk_aliases('a', 'A')

    def test_on_disk_unicode_aliases(self):
        self.check_on_disk_aliases('é', 'e\u0301')

    def test_missing_or_unknown_cli_flag_exits_two(self):
        for args in ([], ['--unknown']):
            result = subprocess.run([sys.executable, '-B', str(TOOL), *args],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2)

    def test_symlink_file_directory_and_root(self):
        target = Path(self.temp.name) / 'external'
        target.write_bytes(b'benign synthetic receipt\n')
        link = self.root / 'station/evidence.json'
        link.unlink()
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('Platform cannot create symlinks: ' + type(exc).__name__)
        self.verify()
        link.unlink()
        link.parent.rmdir()
        external = Path(self.temp.name) / 'external-directory'
        external.mkdir()
        (external / 'evidence.json').write_bytes(target.read_bytes())
        link = self.root / 'station'
        link.symlink_to(external, target_is_directory=True)
        self.verify()
        link.unlink()
        root_link = Path(self.temp.name) / 'root-link'
        root_link.symlink_to(self.root, target_is_directory=True)
        self.verify(checkpoint=str(root_link))

    def test_hardlink_is_not_private_generation(self):
        try:
            os.link(self.root / 'station/evidence.json', Path(self.temp.name) / 'alias')
        except (OSError, NotImplementedError) as exc:
            self.skipTest('Platform cannot create hardlinks: ' + type(exc).__name__)
        self.verify()


if __name__ == '__main__':
    unittest.main()
