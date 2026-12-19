"""Private stdio worker for the trusted desktop panel, never an HTTP service."""
import contextlib
import io
import json
import platform
import sys
from pathlib import Path

import app_operations as ops
import check_environment
import duke_client
import setup_assistant
import station
import team_dashboard
import cases
from ui_messages import summary

ROOT = Path(__file__).resolve().parent


def owned_webui():
    machine = station.Station(ROOT)
    owned = machine.ownership('Preflight')
    matches = []
    for identity in owned['ids']:
        row = json.loads(machine.command('inspect', identity))[0]
        if row['Config']['Labels'].get('com.docker.compose.service') == 'openwebui':
            if not row.get('State', {}).get('Running'):
                raise ValueError('WebUI is not running. Start SAFE or LIVE first.')
            bindings = ((row.get('NetworkSettings') or {}).get('Ports') or {}).get('8080/tcp') or []
            if len(bindings) != 1 or bindings[0]['HostIp'] != '127.0.0.1':
                raise ValueError('Embedded chat requires a verified loopback-only WebUI port')
            port = int(bindings[0]['HostPort'])
            if not 1 <= port <= 65535: raise ValueError('Invalid WebUI port')
            matches.append('http://127.0.0.1:' + str(port))
    if len(matches) != 1: raise ValueError('No unique owned WebUI service found')
    return {'origin': matches[0]}


def dispatch(action, args):
    if not isinstance(args, dict): raise ValueError('Invalid action arguments')
    phrase = args.get('phrase', '')
    if action == 'info':
        return {'root': str(ROOT), 'system': platform.system(), 'tools': team_dashboard.load_catalog(), 'cases': cases.list_cases()}
    if action == 'prerequisites': return setup_assistant.check_prerequisites(platform.system())
    if action == 'models': return ops.installed_models()
    if action == 'webui': return owned_webui()
    if action == 'preflight': return check_environment.check()
    if action == 'save':
        if phrase != 'SAVE PROFILE': raise ValueError('Type SAVE PROFILE to freeze the profile')
        models = ops.installed_models()['models']
        chat, embedding, tokens = args.get('chat'), args.get('embedding'), args.get('context')
        if ('completion' not in models.get(chat, {}).get('capabilities', []) or
                'embedding' not in models.get(embedding, {}).get('capabilities', []) or
                str(tokens) not in ops.context_choices(models.get(chat, {}))):
            raise ValueError('Select installed models with matching capabilities and a listed context')
        return station.Station(ROOT).initialize(chat, embedding, int(tokens))
    if action == 'safe': return station.Station(ROOT).start()
    if action == 'live': return station.Station(ROOT).start(True, phrase)
    if action == 'stop': return station.Station(ROOT).stop()
    if action == 'pull': return ops.pull_model(args.get('name'), phrase)
    if action == 'import': return ops.import_corpus(args.get('key'), phrase, args.get('case_id', 'refund-marker-v1'))
    if action == 'provision': return ops.provision(args.get('key'), args.get('corpus'), phrase, args.get('case_id'))
    if action == 'compare': return ops.compare(args.get('key'), args.get('corpus'), phrase, args.get('case_id'))
    if action == 'keyword': return ops.keyword(phrase, args.get('case_id', 'refund-marker-v1'))
    if action == 'control':
        if phrase != 'INSTALL CONTROL': raise ValueError('Type INSTALL CONTROL to replace the Blue control')
        return ops.install_control(args.get('control'))
    if action == 'builtin_control':
        if phrase != 'INSTALL CONTROL': raise ValueError('Type INSTALL CONTROL to replace the Blue control')
        return ops.install_builtin_control(args.get('control_id'))
    if action == 'duke_probe': return duke_client.probe()
    if action == 'duke_models': return duke_client.models(args.get('key'))
    if action == 'duke_chat':
        if phrase != 'SEND DUKE': raise ValueError('Type SEND DUKE to send your ordinary question')
        return duke_client.chat(args.get('key'), args.get('model'), args.get('prompt'))
    if action in ('verify', 'export'):
        metadata = ops.bundle_metadata(args.get('bundle'), args.get('member'), args.get('team'), args.get('station'))
        if action == 'verify': return ops.verify(args.get('bundle'), metadata)
        return ops.export(args.get('bundle'), metadata, args.get('destination'))
    if action == 'intake': return ops.intake(args.get('bundle'), args.get('submission'))
    raise ValueError('Unsupported desktop action')


def redact(value, key):
    if isinstance(value, str): return value.replace(key, '[redacted]') if key else value
    if isinstance(value, list): return [redact(v, key) for v in value]
    if isinstance(value, dict): return {k: redact(v, key) for k, v in value.items()}
    return value


def respond(message):
    key = ''
    try:
        if not isinstance(message, dict) or set(message) != {'action', 'args'}:
            raise ValueError('Invalid desktop request')
        key = message['args'].get('key', '') if isinstance(message['args'], dict) else ''
        if key and (not isinstance(key, str) or len(key) < 8 or any(c.isspace() or c in '\\"' for c in key)):
            raise ValueError('Enter a complete API key without spaces, quotes or backslashes.')
        # Provider/library prints must never pollute the protocol or leak keys to a log.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = dispatch(message['action'], message['args'])
        return json.dumps(redact({'ok': True, 'data': result, 'message': summary(result)}, key), ensure_ascii=False)
    except Exception as exc:
        detail = str(exc) if isinstance(exc, (ValueError, duke_client.CheckError)) else type(exc).__name__ + ': check the selected files or service, then try again.'
        if isinstance(key, str) and key: detail = detail.replace(key, '[redacted]')
        return json.dumps({'ok': False, 'message': detail}, ensure_ascii=False)


def serve():
    output = sys.stdout
    # Same folder lock as the Tk app. A second operator cannot start concurrently.
    try:
        lock = (ROOT / '.arcade-app.lock').open('a+b')
    except OSError:
        output.write(json.dumps({'ok': False, 'message': 'Station folder is not writable. Extract ARCADE to a permanent writable local folder.'}) + '\n'); output.flush()
        return
    try:
        try:
            if platform.system() == 'Windows':
                import msvcrt
                if lock.seek(0, 2) == 0: lock.write(b'0'); lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            output.write(json.dumps({'ok': False, 'message': 'This station folder is already open. Close its other ARCADE window first.'}) + '\n'); output.flush()
            return
        while True:
            line = sys.stdin.buffer.readline(65537)
            if not line: break
            if len(line) > 65536 or not line.endswith(b'\n'): break
            try: message = json.loads(line)
            except (ValueError, UnicodeError): message = None
            output.write(respond(message) + '\n'); output.flush()
    finally:
        lock.close()


if __name__ == '__main__': serve()
