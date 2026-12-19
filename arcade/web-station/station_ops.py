"""Operate one existing native-member station. No service or state initialization."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import time
from urllib.parse import urlsplit
import uuid

SOURCE = Path(__file__).resolve()


def compatible(version):
    if tuple(version[:2]) < (3, 12):
        raise ValueError('Python 3.12 or later required; select a compatible local executable.')


def existing_file(value):
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_file() or path.is_symlink():
        raise ValueError(f'Provide an absolute existing regular file: {path}')
    return path.resolve()


@contextlib.contextmanager
def database(path):
    with contextlib.closing(sqlite3.connect(existing_file(path).as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        yield db


def active_work(store):
    with database(Path(store) / 'runs.sqlite3') as db:
        return sum(db.execute(f"SELECT count(*) FROM {table} WHERE state IN ('running','stop_requested')").fetchone()[0]
                   for table in ('runs', 'schedules'))


def free_port(port):
    if not 1 <= port <= 65535:
        raise ValueError('Use a port from 1 through 65535.')
    try:
        with socket.socket() as probe:
            if os.name == 'nt':
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                # Match ThreadingHTTPServer on POSIX when a previous connection is in TIME_WAIT.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(('127.0.0.1', port))
    except OSError as exc:
        raise ValueError(f'Local port {port} unavailable: {exc}. Inspect its owner; do not stop unrelated processes.') from None


def preflight(record):
    compatible(sys.version_info)
    with database(record['members']) as db:
        if 'epoch' not in {row[1] for row in db.execute('PRAGMA table_info(members)')}:
            raise ValueError('Legacy member database: drain/back up and request an explicit migration decision.')
        for table in ('members', 'invitations', 'sessions'):
            db.execute(f'SELECT count(*) FROM {table}').fetchone()
    if active_work(record['store']):
        raise ValueError('Existing store contains active/interrupted experiments. Drain or inspect recovery after backup; no automatic restart.')
    lock = existing_file(Path(record['store']) / 'worker.lock')
    try:
        with lock.open('r+b') as stream:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(stream, fcntl.LOCK_UN)
    except OSError:
        raise ValueError('Another worker owns this existing store. Never delete worker.lock; stop the exact owner first.') from None
    origin = urlsplit(record['origin'])
    if (origin.scheme != 'https' or not origin.hostname or origin.username or origin.password
            or origin.path not in ('', '/') or origin.query or origin.fragment):
        raise ValueError('Use the existing HTTPS origin, without credentials, path, query or fragment.')
    origin.port  # reject invalid port syntax
    if bool(record.get('tls_cert')) != bool(record.get('tls_key')):
        raise ValueError('Provide both --tls-cert and --tls-key, or --proxy for an existing approved HTTPS proxy.')
    if record.get('tls_cert'):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(existing_file(record['tls_cert']), existing_file(record['tls_key']))
    elif not record.get('proxy'):
        raise ValueError('Provide existing TLS files or explicitly select --proxy for your existing approved HTTPS proxy.')
    if record['max_rounds'] < 1:
        raise ValueError('--max-rounds must be positive; reuse the recorded station limit.')
    free_port(record['port'])


def process_identity(pid, *, launching=False):
    if os.name == 'nt':
        # Literal numeric PID only; no record text is interpolated into shell code.
        command = (f'$p=Get-CimInstance Win32_Process -Filter "ProcessId = {int(pid)}" -ErrorAction Stop; '
                   'if($p){[ordered]@{birth=$p.CreationDate.ToUniversalTime().ToString("o");'
                   'executable=$p.ExecutablePath;command=$p.CommandLine}|ConvertTo-Json -Compress}')
        shell = str(Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe')
        result = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command', command],
                                capture_output=True, text=True, timeout=30 if launching else 10)
        if result.returncode:
            raise ValueError('Process identity query failed; no process will be signalled. '
                             'Check Win32_Process/CIM access. ' + result.stderr.strip())
        if not result.stdout.strip():
            return None
        identity = json.loads(result.stdout)
        with windows_process(pid) as (_, _, birth):
            identity['win_birth'] = birth
        return identity
    result = subprocess.run(['/bin/ps', '-p', str(int(pid)), '-o', 'lstart=', '-o', 'command='],
                            capture_output=True, text=True, timeout=5)
    if result.returncode == 1 and not result.stdout.strip():
        return None
    if result.returncode:
        raise ValueError('Process identity query failed; no process will be signalled.')
    return {'birth_command': result.stdout.strip()}


@contextlib.contextmanager
def windows_process(pid, terminate=False):
    """Hold the process object, so PID reuse cannot redirect a Windows stop."""
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    api.OpenProcess.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    api.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    api.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    handle = api.OpenProcess(0x1000 | (1 if terminate else 0), False, int(pid))
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not api.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        birth = str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        yield api, handle, birth
    finally:
        api.CloseHandle(handle)


def validate_launch_identity(record, identity):
    command = identity.get('command', identity.get('birth_command', '')) if identity else ''
    if (not record.get('token') or record['token'] not in command or str(SOURCE) not in command
            or not record.get('python')
            or (os.name == 'nt' and os.path.normcase(identity.get('executable', '')) != os.path.normcase(record['python']))):
        raise ValueError('Cannot prove launch identity (source, executable and token); startup/signalling refused. '
                         'Use the prepared resolved source and an actual interpreter executable, not a launcher; inspect retained logs.')


def owned(record):
    if not record.get('pid') or not record.get('identity'):
        raise ValueError('No started process identity. Inspect stderr/stdout; do not rerun blindly.')
    current = process_identity(record['pid'])
    if current is None:
        return False
    if current != record['identity']:
        raise ValueError('PID identity changed; refusing to signal an unrelated process.')
    validate_launch_identity(record, current)
    return True


def save(path, record):
    temporary = path.with_name(path.name + '.' + str(uuid.uuid4()) + '.tmp')
    with temporary.open('x', encoding='utf-8') as out:
        json.dump(record, out, indent=2)
    os.replace(temporary, path)


def read_record(path):
    path = existing_file(path)
    record = json.loads(path.read_text('utf-8'))
    if record.get('source') != str(SOURCE) or record.get('session') != str(path):
        raise ValueError('Session belongs to a different source/path; use its original checkout helper.')
    uuid.UUID(record['token'])
    return path, record


def stop(record, wait):
    deadline = time.monotonic() + wait
    while owned(record):
        if not active_work(record['store']):
            break
        if time.monotonic() >= deadline:
            raise ValueError('Experiments are active; use Stop schedule / Stop after current request and wait. No process stopped.')
        print('Waiting for active experiments to settle...', flush=True)
        time.sleep(min(1, max(0, deadline - time.monotonic())))
    else:
        print('Stopped; retained session and logs.')
        return
    if not owned(record) or active_work(record['store']):
        raise ValueError('Process/work changed before stop; inspect status and retry during the maintenance window.')
    if os.name == 'nt':
        # Terminate only the held process object, after rechecking identity and work.
        with windows_process(record['pid'], terminate=True) as (api, handle, birth):
            if birth != record['identity']['win_birth'] or not owned(record) or active_work(record['store']):
                raise ValueError('Process/work changed before stop; no process stopped.')
            if not api.TerminateProcess(handle, 0):
                import ctypes
                raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.kill(record['pid'], signal.SIGTERM)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not owned(record):
            print('Stopped; retained session and logs.')
            return
        time.sleep(.25)
    raise ValueError('Stop not confirmed after 15 seconds. Retain session/logs and inspect; no forced retry.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    values = list(sys.argv[1:] if argv is None else argv)
    if any(v.lower() == '--live' and v != '--live' for v in values):
        parser.error('Use lowercase --live after the script name; --Live is not a PowerShell switch.')
    sub = parser.add_subparsers(dest='action', required=True)
    prepare = sub.add_parser('prepare', allow_abbrev=False)
    for option in ('session', 'stdout', 'stderr', 'members', 'store', 'origin'):
        prepare.add_argument('--' + option, required=True)
    prepare.add_argument('--port', type=int, required=True)
    prepare.add_argument('--max-rounds', type=int, required=True)
    prepare.add_argument('--tls-cert')
    prepare.add_argument('--tls-key')
    prepare.add_argument('--proxy', action='store_true')
    prepare.add_argument('--live', action='store_true')
    for action in ('start', 'run', 'status', 'stop', 'wait'):
        child = sub.add_parser(action, allow_abbrev=False)
        child.add_argument('--session', required=True)
        if action == 'run':
            child.add_argument('--token', required=True)
        if action == 'stop':
            child.add_argument('--wait', type=float, default=0)
    args = parser.parse_args(values)
    try:
        compatible(sys.version_info)
        if args.action == 'prepare':
            record = vars(args).copy()
            record.pop('action')
            paths = [Path(record[key]).expanduser() for key in ('session', 'stdout', 'stderr')]
            for path in paths:
                if not path.is_absolute() or not path.parent.is_dir() or path.exists() or path.is_symlink():
                    raise ValueError(f'Choose a new absolute session/log filename in an existing private directory: {path}')
                if path.resolve().is_relative_to(SOURCE.parent.parent):
                    raise ValueError('Session/logs must be outside the source checkout, in an operator-private directory.')
            if len(set(paths)) != 3:
                raise ValueError('Session, stdout and stderr paths must be different.')
            record.update(source=str(SOURCE), python=str(Path(sys.executable).resolve()), token=str(uuid.uuid4()))
            record['members'] = str(existing_file(record['members']))
            record['store'] = str(existing_file(Path(record['store']) / 'runs.sqlite3').parent)
            preflight(record)
            for key, path in zip(('session', 'stdout', 'stderr'), paths):
                record[key] = str(path.resolve())
            # Unique files, never overwrite previous launch evidence.
            for path in paths[1:]:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                os.close(descriptor)
            with paths[0].open('x', encoding='utf-8') as out:
                json.dump(record, out, indent=2)
            print(json.dumps(record))
            return
        path, record = read_record(args.session)
        if str(Path(sys.executable).resolve()) != record['python']:
            raise ValueError('Use the exact Python executable recorded at launch: ' + record['python'])
        if args.action == 'run':
            if args.token != record['token'] or record.get('pid'):
                raise ValueError('Session already used or launch token differs. Inspect retained evidence; choose new files only after maintenance checks.')
            # Retained exclusive receipt makes a failed or concurrent launch non-repeatable.
            try:
                with path.with_name(path.name + '.started').open('x', encoding='utf-8') as receipt:
                    receipt.write(record['token'])
            except FileExistsError:
                raise ValueError('Session launch already attempted; inspect retained logs/session. Never rerun blindly.') from None
            preflight(record)
            identity = process_identity(os.getpid(), launching=True)
            validate_launch_identity(record, identity)
            record.update(pid=os.getpid(), identity=identity)
            save(path, record)
            import cloud_workspace
            values = ['--members', record['members'], '--store', record['store'], '--origin', record['origin'],
                      '--port', str(record['port']), '--max-rounds', str(record['max_rounds'])]
            if record.get('tls_cert'):
                values += ['--tls-cert', record['tls_cert'], '--tls-key', record['tls_key']]
            if record['live']:
                values += ['--live']
            print('Starting existing station in ' + ('LIVE' if record['live'] else 'SAFE') + ' mode; reconnect keys after restart.', flush=True)
            cloud_workspace.main(values)
        elif args.action == 'start':
            if os.name == 'nt':
                raise ValueError('On Windows use station.ps1 start for Start-Process -WindowStyle Hidden.')
            if record.get('pid'):
                raise ValueError('Session already used; inspect status/logs instead of rerunning.')
            with open(record['stdout'], 'ab') as out, open(record['stderr'], 'ab') as err:
                subprocess.Popen([record['python'], '-B', str(SOURCE), 'run', '--session', str(path), '--token', record['token']],
                                 stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
            main(['wait', '--session', str(path)])
        elif args.action == 'stop':
            if not 0 <= args.wait <= 86400:
                raise ValueError('--wait must be seconds from 0 through 86400.')
            stop(record, args.wait)
        elif args.action == 'wait':
            # A cold Windows worker and the separate CIM identity checks can take
            # longer than 15 seconds. Keep both ownership and reachability required.
            deadline = time.monotonic() + (45 if os.name == 'nt' else 15)
            while time.monotonic() < deadline:
                _, record = read_record(path)
                if record.get('pid') and owned(record):
                    try:
                        with socket.create_connection(('127.0.0.1', record['port']), timeout=.25):
                            print('Running; verify trusted browser URL: ' + record['origin'])
                            print('stdout: ' + record['stdout'] + '\nstderr: ' + record['stderr'])
                            return
                    except OSError:
                        pass
                time.sleep(.25)
            raise ValueError('Startup not confirmed. Inspect stdout/stderr before any retry: ' + record['stderr'])
        else:
            print(('Running' if owned(record) else 'Stopped') + '; active experiments: ' + str(active_work(record['store'])))
            print('origin: ' + record['origin'] + '\nstdout: ' + record['stdout'] + '\nstderr: ' + record['stderr'])
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f'Stopped: {exc}\n')


if __name__ == '__main__':
    if os.name != 'nt':
        os.umask(0o077)
    main()
