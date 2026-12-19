"""Focused source and native-resource branding regressions."""
import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]


def load_check():
    spec = importlib.util.spec_from_file_location('branding', ROOT / 'tools/check_packaging_branding.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BrandingTests(unittest.TestCase):
    def setUp(self):
        self.check = load_check()

    def fixture(self, folder):
        root = Path(folder).resolve()
        for scope in ('team-station/assets', 'desktop-station/assets', 'team-station/desktop-shell/assets', 'web-station/assets'):
            shutil.copytree(ROOT / scope, root / scope)
        for name in self.check.FREEZERS:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, path)
        return root

    def test_current_artwork_and_routes(self):
        self.check.check_sources(ROOT)

    def test_missing_and_changed_inputs_fail(self):
        for mode in ('missing', 'changed'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                root = self.fixture(folder)
                path = root / 'desktop-station/assets/arcade.ico'
                if mode == 'missing':
                    path.unlink()
                else:
                    path.write_bytes(b'default or different artwork')
                with self.assertRaises(ValueError):
                    self.check.check_sources(root)

    def test_website_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.fixture(folder)
            (root / 'web-station/assets/arcade-32.png').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                self.check.check_sources(root)

    def test_unknown_freezer_and_default_icon_fail(self):
        for source in ("import nuitka\n", "cmd = ['python', '-m', 'PyInstaller', '--icon', 'NONE']\n"):
            with tempfile.TemporaryDirectory() as folder:
                root = self.fixture(folder)
                (root / 'new_build.py').write_text(source)
                with self.assertRaises(ValueError):
                    self.check.check_sources(root)

    def test_existing_route_without_icon_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.fixture(folder)
            path = root / 'evidence-pilot/build.py'
            path.write_text(path.read_text().replace('--icon', '--removed'))
            with self.assertRaises(ValueError):
                self.check.check_sources(root)

    def test_staged_copy_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            # macOS exposes its system temp directory through /var -> /private/var.
            stage = Path(folder).resolve()
            shutil.copytree(ROOT / 'team-station/assets', stage / 'assets')
            self.check.check_asset_dir(stage / 'assets', ROOT)
            (stage / 'assets/arcade.icns').write_bytes(b'wrong')
            with self.assertRaises(ValueError):
                self.check.check_asset_dir(stage / 'assets', ROOT)

    def test_each_builder_refuses_missing_icon_before_side_effects(self):
        for route in self.check.FREEZERS:
            with self.subTest(route=route), tempfile.TemporaryDirectory() as folder:
                spec = importlib.util.spec_from_file_location('route_under_test', ROOT / route)
                module = importlib.util.module_from_spec(spec)
                sys.path.insert(0, str(ROOT / 'team-station/tools'))
                spec.loader.exec_module(module)
                output = Path(folder) / 'must-not-exist'
                with patch('subprocess.run', side_effect=AssertionError('Build started before validation')):
                    if route.startswith('team-station'):
                        with patch.object(module.build_release, 'ROOT', Path(folder) / 'team-station'), self.assertRaises(ValueError):
                            module.build(output)
                    else:
                        with patch.object(module, 'REPO', Path(folder)), patch.object(sys, 'argv', [route, str(output)]), self.assertRaises(ValueError):
                            module.main()
                self.assertFalse(output.exists())

    def test_mac_bundle_missing_or_wrong_resource_fails(self):
        import plistlib
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder).resolve() / 'ARCADE.app'
            resources = app / 'Contents/Resources'
            resources.mkdir(parents=True)
            plist = app / 'Contents/Info.plist'
            plist.write_bytes(plistlib.dumps({'CFBundleIconFile': 'arcade.icns'}))
            with self.assertRaises(ValueError):
                self.check.check_app(app, ROOT)
            shutil.copyfile(ROOT / 'team-station/assets/arcade.icns', resources / 'arcade.icns')
            self.check.check_app(app, ROOT)
            (resources / 'arcade.icns').write_bytes(b'wrong')
            with self.assertRaises(ValueError):
                self.check.check_app(app, ROOT)


if __name__ == '__main__':
    unittest.main()
