"""Launch a disposable, loopback-only, three-role SAFE workspace."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import socket
import ssl
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web-station"))
import cloud_members
import cloud_workspace

ROLES = ("red", "blue", "harness")


@contextmanager
def new_session():
    """Keep test identities separate from all pre-existing member stores."""
    base = Path(tempfile.gettempdir()).resolve()
    if base.is_relative_to(ROOT.parent):
        raise ValueError("Choose a private temporary directory outside the checkout.")
    with tempfile.TemporaryDirectory(prefix="arcade-safe-", dir=base) as temp:
        database = Path(temp) / "members.sqlite3"
        store = Path(temp) / "runs"
        store.mkdir(mode=0o700)
        members = cloud_members.Members(database)
        codes = {role: members.issue(role, "Synthetic " + role, [role]) for role in ROLES}
        grant = {"members": list(ROLES), "source": "mixed-red", "rounds": 2}
        (store / "shared-case-members.json").write_text(
            json.dumps({"synthetic-policy-v1": grant}), encoding="utf-8")
        yield database, store, codes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cert", type=Path, required=True, help="Trusted localhost certificate")
    parser.add_argument("--key", type=Path, required=True, help="Matching private key")
    parser.add_argument("--port", type=int, default=8446)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Choose a port between 1024 and 65535.")
    if not sys.stdout.isatty() or not sys.stdin.isatty():
        parser.error("Use a private interactive terminal without redirection.")
    cert, key = args.cert.resolve(), args.key.resolve()
    if any(p.is_relative_to(ROOT.parent) for p in (cert, key)):
        parser.error("Keep TLS files outside the repository.")
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
    except (OSError, ValueError):
        parser.error("The certificate and private key could not be loaded.")
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", args.port))
    except OSError:
        parser.error("Local port unavailable. Choose another port with --port.")
    origin = f"https://localhost:{args.port}"
    with new_session() as (database, store, codes):
        print("Disposable SAFE session. Only use these links on this computer.")
        print("Each link works once. Use three separate browser profiles.")
        print("Stop with Ctrl+C. Closing this session removes its temporary data.")
        for role, code in codes.items():
            print(f"{role.title():8} {origin}/join#{code}", flush=True)
        cloud_workspace.main([
            "--members", str(database), "--store", str(store),
            "--origin", origin, "--port", str(args.port),
            "--tls-cert", str(cert), "--tls-key", str(key),
        ])


if __name__ == "__main__":
    main()
