"""Packaging boundaries and OS lease regression checks (no native install claims)."""
import importlib.util
from pathlib import Path
import tempfile
import unittest


class PackagingTests(unittest.TestCase):
    def test_windows_architecture_contract_rejects_substitution(self):
        import build
        with self.assertRaises(KeyError):
            build.windows_target('win32')
        self.assertEqual(build.windows_target('win-amd64'), ('x64', 0x8664, 64, 'x64compatible'))
        self.assertEqual(build.windows_target('win-arm64'), ('arm64', 0xaa64, 64, 'arm64'))
        with self.assertRaises(KeyError):
            build.windows_target('linux-x86_64')

    def test_manifest_and_payload_agree_with_downloaded_compiler(self):
        import build
        from distribution import verify_resources
        import json, shutil
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder) / 'stage'
            stage.mkdir()
            (stage / 'inno').mkdir()
            (stage / 'inno/ISCC.exe').write_bytes(b'build compiler, must not ship')
            (stage / 'innosetup.exe').write_bytes(b'build installer, must not ship')
            (stage / 'web-station').mkdir()
            (stage / 'web-station/source.py').write_bytes(b'actual resource')
            manifest = build.resource_manifest(stage)
            self.assertEqual(set(manifest['files']), {'web-station/source.py'})
            bundle = Path(folder) / 'bundle'
            bundle.mkdir()
            for child in build.payload_children(stage):
                shutil.copytree(child, bundle / child.name) if child.is_dir() else shutil.copyfile(child, bundle / child.name)
            (bundle / 'build-manifest.json').write_text(json.dumps(manifest))
            self.assertEqual(verify_resources(bundle)['version'], build.VERSION)

    def test_runtime_allowlist_excludes_state_and_test_secrets(self):
        import build
        files = build.runtime_files()
        names = {p.relative_to(build.REPO).as_posix() for p in files}
        self.assertIn('web-station/cloud-ui/app.js', names)
        self.assertIn('web-station/catalog/cases.json', names)
        self.assertIn('web-station/cloud_runs.py', names)
        self.assertIn('web-station/granite_guard.py', names)
        self.assertTrue(any('/cases/' in n for n in names))
        self.assertFalse(any('/tests/' in n or '/state/' in n or n.endswith(('.pem', '.key', '.sqlite3')) for n in names))

    def test_runtime_rejects_models_runtimes_and_private_files(self):
        import build
        for name in ('model.gguf', 'model.safetensors', 'model.bin', 'weights.pt',
                     'ollama.exe', '.env', 'secret.key', 'runs.sqlite3-wal',
                     'sha256-123456', 'worker.log'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                build.validate_runtime_input(build.REPO / 'web-station' / name)

    def test_manifest_detects_changed_resource(self):
        from distribution import verify_resources
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            import hashlib, json
            (root / 'resource.txt').write_bytes(b'original')
            (root / 'build-manifest.json').write_text(json.dumps({'version': '1.0.0', 'files': {'resource.txt': hashlib.sha256(b'original').hexdigest()}}))
            self.assertEqual(verify_resources(root)['version'], '1.0.0')
            (root / 'resource.txt').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'resource'):
                verify_resources(root)

    def test_installation_shared_lease_refuses_exclusive(self):
        from distribution import installation_lease
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'install.lock'
            path.touch()
            with installation_lease(path):
                with installation_lease(path):
                    with self.assertRaises(OSError):
                        with installation_lease(path, exclusive=True):
                            pass
            with installation_lease(path, exclusive=True):
                pass


if __name__ == '__main__':
    unittest.main()
