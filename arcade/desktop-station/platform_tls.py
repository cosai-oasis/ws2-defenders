"""Adapted from evidence-pilot/local_launcher.py; private per-app CA staging.

The caller must obtain explicit GUI consent before calling provision().
"""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from desktop_backend import ROOT


def provision(state):
    cert, key, ca = (state / name for name in ('localhost.pem', 'localhost-key.pem', 'arcade-local-ca.pem'))
    if any(p.exists() for p in (cert, key, ca)):
        raise ValueError('Existing certificate files were preserved. Request repair before setup.')
    with TemporaryDirectory(prefix='tls-setup-', dir=state) as temporary:
        staging = Path(temporary)
        try:
            if sys.platform == 'darwin':
                from mac_desktop_tls import generate, install_trust
                generate(staging)
                install_trust(staging / 'rootCA.pem', staging / 'localhost.pem')
            elif sys.platform == 'win32':
                helper = ROOT / 'desktop-station/mkcert.exe'
                if not helper.is_file():
                    raise ValueError('The bundled HTTPS setup tool is missing. Obtain the complete desktop distribution; no system Python/tool installation is needed.')
                subprocess.run([str(helper), '-install', '-cert-file', str(staging / cert.name),
                                '-key-file', str(staging / key.name), 'localhost'],
                               env=dict(os.environ, CAROOT=str(staging), TRUST_STORES='system'),
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=120, check=True)
            else:
                raise ValueError('Native TLS provisioning currently supports Windows and macOS only.')
        except subprocess.SubprocessError:
            raise ValueError('Local HTTPS approval did not finish. Check the system prompt and retry setup; no experiment data was removed.') from None
        for source, target in ((staging / 'rootCA.pem', ca), (staging / key.name, key), (staging / cert.name, cert)):
            source.replace(target)
