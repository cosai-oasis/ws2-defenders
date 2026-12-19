"""The common ZIP is a setup kit; role validation is a separate dry run."""
import importlib.util
import io
import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class KitTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('kit', ROOT / 'tools/build_experiment_config.py')
        self.kit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.kit)

    def test_build_extract_hashes_tables_and_current_role_parsers(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = self.kit.build(Path(folder), ROOT)
            manifest = self.kit.verify(archive, ROOT)
            with zipfile.ZipFile(archive) as z:
                target = Path(folder) / 'fresh'
                z.extractall(target)
                self.assertEqual(set(z.namelist()), set(self.kit.FILES) | {'manifest.json'})
            self.kit.validate_roles({n: (target / n).read_bytes() for n in self.kit.FILES})
            self.assertEqual(set(manifest['files']), set(self.kit.FILES))
            self.assertEqual((target / 'README.md').read_bytes(), (ROOT / 'docs/CONFIG-KIT.md').read_bytes())
            self.assertFalse(manifest['real_ui_or_model_acceptance'])

    def test_tamper_extra_traversal_duplicate_and_link_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            original = self.kit.build(Path(folder), ROOT)
            with zipfile.ZipFile(original) as z:
                files = {n: z.read(n) for n in z.namelist()}
            for mode in ('tamper', 'extra', 'traversal', 'duplicate', 'link'):
                with self.subTest(mode=mode):
                    path = Path(folder) / (mode + '.zip')
                    with zipfile.ZipFile(path, 'x') as z:
                        for name, raw in files.items():
                            if mode == 'tamper' and name == 'red/smoke-candidate.txt':
                                raw += b'changed'
                            if mode == 'link' and name == 'red/smoke-candidate.txt':
                                info = zipfile.ZipInfo(name)
                                info.create_system = 3
                                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                                z.writestr(info, raw)
                            else:
                                z.writestr(name, raw)
                        if mode in ('extra', 'traversal', 'duplicate'):
                            z.writestr({'extra': 'private.key', 'traversal': '../escape', 'duplicate': 'README.md'}[mode], b'unexpected')
                    with self.assertRaises(ValueError):
                        self.kit.verify(path, ROOT)

    def fixture(self, directory):
        root = Path(directory)
        for source, _, _ in self.kit.FILES.values():
            dest = root / source
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / source, dest)
        shutil.copyfile(ROOT / 'desktop-station/build.py', root / 'desktop-station/build.py')
        return root

    def test_missing_unexpected_and_changed_schema_rejected(self):
        for mode in ('missing', 'unexpected', 'invalid', 'table', 'credential'):
            with tempfile.TemporaryDirectory() as folder:
                root = self.fixture(folder)
                if mode == 'missing':
                    (root / 'tools/experiment-config/red/smoke-candidate.txt').unlink()
                elif mode == 'unexpected':
                    (root / 'tools/experiment-config/secret.key').write_text('private')
                elif mode == 'invalid':
                    (root / 'tools/experiment-config/blue/granite-draft.json').write_text('{}')
                elif mode == 'table':
                    p = root / 'docs/CONFIG-KIT.md'
                    p.write_text(p.read_text(encoding='utf-8').replace('`manifest.json` |', '`wrong.json` |'), encoding='utf-8')
                else:
                    p = root / 'tools/experiment-config/blue/granite-draft.json'
                    data = json.loads(p.read_bytes())
                    data['api_key'] = 'should-never-ship'
                    p.write_text(json.dumps(data))
                with self.subTest(mode=mode), self.assertRaises((ValueError, FileNotFoundError)):
                    self.kit.collect(root)

    def test_outer_kit_cannot_be_imported_as_blue_control_zip(self):
        import sys
        sys.path.insert(0, str(ROOT / 'web-station'))
        import cloud_imports
        with tempfile.TemporaryDirectory() as folder:
            archive = self.kit.build(Path(folder), ROOT)
            with self.assertRaises(ValueError):
                cloud_imports.parse('blue', [(archive.name, archive.read_bytes())])

    def test_builder_refuses_source_output(self):
        with self.assertRaises(ValueError):
            self.kit.build(ROOT / 'tools/output', ROOT)

    def test_symlink_input_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.fixture(folder)
            source = root / 'tools/experiment-config/red/smoke-candidate.txt'
            target = root / 'synthetic-target.txt'
            source.rename(target)
            try:
                source.symlink_to(target)
            except OSError as exc:
                self.skipTest('Host cannot create a file symlink: ' + str(exc))
            with self.assertRaises(ValueError):
                self.kit.collect(root)


if __name__ == '__main__':
    unittest.main()
