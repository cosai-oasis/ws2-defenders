"""Run the native station suite, with the Linux container check in its own job."""
import argparse
import os
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
WITNESS = 'test_transport_recovery.Acceptance.test_packaged_witness'


def tests(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from tests(test)
        else:
            yield test


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', choices=('native', 'container', 'all'), default='all')
    parser.add_argument('--verbose', action='store_true', help='List each test and any skip reasons')
    args = parser.parse_args()
    os.chdir(ROOT)
    sys.path[:0] = [str(ROOT / folder) for folder in ('desktop-station', 'web-station')]
    # Resolve the platform temp alias once. Production checks still reject linked paths.
    base = Path(tempfile.gettempdir()).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        temp = str(Path(tmp).resolve(strict=True))
        tempfile.tempdir = temp
        for variable in ('TEMP', 'TMP', 'TMPDIR'):
            os.environ[variable] = temp
        if args.job == 'container':
            sys.path.insert(0, str(ROOT / 'web-station/tests'))
            import test_000_offline_guard  # noqa: F401
            suite = unittest.defaultTestLoader.loadTestsFromName(WITNESS)
            if [t.id() for t in tests(suite)] != [WITNESS]:
                raise RuntimeError('Container test missing')
        else:
            found = [t for directory in ('web-station/tests', 'desktop-station/tests')
                     for t in tests(unittest.defaultTestLoader.discover(directory))]
            if sum(t.id() == WITNESS for t in found) != 1 or len(found) < 2:
                raise RuntimeError('Station suite incomplete')
            suite = unittest.TestSuite(t for t in found if args.job == 'all' or t.id() != WITNESS)
        print(f'{args.job}: {suite.countTestCases()} tests', flush=True)
        result = unittest.TextTestRunner(verbosity=2 if args.verbose else 1).run(suite)
        return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
