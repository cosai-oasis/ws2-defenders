"""Copied from evidence-pilot/mac_pilot_tls.py for the desktop experiment.

Original platform OpenSSL/Keychain implementation retained with attribution.
"""

import ssl
import subprocess
from pathlib import Path


def _run(*command):
    subprocess.run(command, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, text=True, errors='replace', timeout=90)


def failure_code(exc):
    if isinstance(exc, subprocess.TimeoutExpired):
        return 'timed out waiting for macOS'
    detail = (getattr(exc, 'stderr', None) or '').lower()
    if 'no user interaction' in detail or 'interaction is not allowed' in detail:
        return 'macOS could not show the approval prompt'
    if any(word in detail for word in ('denied', 'canceled', 'cancelled', 'not authorized')):
        return 'macOS did not grant approval'
    return f'macOS command exit {exc.returncode}' if isinstance(exc, subprocess.CalledProcessError) else 'macOS command unavailable'


def generate(folder):
    """Generate a localhost leaf. The caller owns the temporary CA key."""
    ca, ca_key = folder / 'rootCA.pem', folder / 'rootCA-key.pem'
    cert, key = folder / 'localhost.pem', folder / 'localhost-key.pem'
    config = folder / 'localhost.cnf'
    config.write_text("""[req]
distinguished_name = dn
[dn]
[root]
basicConstraints = critical,CA:true,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
nameConstraints = critical,permitted;DNS:localhost
[leaf]
basicConstraints = critical,CA:false
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:localhost
authorityKeyIdentifier = keyid
""", encoding='ascii')
    openssl = '/usr/bin/openssl'
    _run(openssl, 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes', '-sha256',
         '-days', '400', '-subj', '/CN=ARCADE Local Pilot CA', '-config', str(config),
         '-extensions', 'root', '-keyout', str(ca_key), '-out', str(ca))
    csr = folder / 'localhost.csr'
    _run(openssl, 'req', '-new', '-newkey', 'rsa:2048', '-nodes', '-sha256',
         '-subj', '/CN=localhost', '-config', str(config), '-keyout', str(key), '-out', str(csr))
    _run(openssl, 'x509', '-req', '-in', str(csr), '-CA', str(ca), '-CAkey', str(ca_key),
         '-CAcreateserial', '-days', '365', '-sha256', '-extfile', str(config),
         '-extensions', 'leaf', '-out', str(cert))


def verify_trust(cert):
    _run('/usr/bin/security', 'verify-cert', '-c', str(cert), '-p', 'ssl', '-s', 'localhost')


def verify_pair(ca, cert):
    try:
        _run('/usr/bin/openssl', 'verify', '-purpose', 'sslserver', '-CAfile', str(ca), str(cert))
    except subprocess.CalledProcessError:
        raise ValueError('The saved localhost certificate is expired, invalid, or does not match its CA. Ask Harness for a certificate reset.') from None


def install_trust(ca, cert):
    verify_pair(ca, cert)
    # Keep trust in the signed-in user's login keychain; Chromium rejects policy-string constraints.
    login = Path.home() / 'Library' / 'Keychains' / 'login.keychain-db'
    _run('/usr/bin/security', 'add-trusted-cert', '-r', 'trustRoot', '-p', 'ssl', '-k', str(login), str(ca))
    verify_trust(cert)


def local_context(cert):
    # Keychain checks hostname and trust. OpenSSL then verifies the same leaf's
    # TLS handshake against the local public CA (or the exact trusted leaf).
    verify_trust(cert)
    ca = cert.with_name('arcade-local-ca.pem')
    if ca.is_file():
        return ssl.create_default_context(cafile=str(ca))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(cert))
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return context
