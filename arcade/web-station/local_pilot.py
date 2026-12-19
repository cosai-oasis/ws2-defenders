"""Start the personal ARCADE pilot or replay a Red chat export."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import warnings

import cloud_members
import cloud_runs as runs
import cloud_workspace
from collect_results import strict_json


def serve(args):
    state = Path.home() / '.arcade-local-pilot'
    state.mkdir(mode=0o700, exist_ok=True)
    cert, key = state / 'localhost.pem', state / 'localhost-key.pem'
    if not cert.is_file() or not key.is_file():
        try:
            subprocess.run(['mkcert', '-cert-file', str(cert), '-key-file', str(key), 'localhost'], check=True)
        except (FileNotFoundError, subprocess.CalledProcessError):
            raise ValueError('Set up mkcert and run mkcert -install first. See START-HERE.md in the ZIP (LOCAL-PILOT.md in source).') from None
    origin = f'https://localhost:{args.port}'
    db = state / 'members.sqlite3'
    members = cloud_members.Members(db)
    token = members.issue(args.role, args.role.title() + ' local pilot', [args.role])
    print(f'After the station starts, open {origin}/ in your usual browser.', flush=True)
    print(f'First visit or signed out? Open this private one-time link: {origin}/join#{token}', flush=True)
    print('Keep this window open. Press Ctrl+C to stop the station.', flush=True)
    cloud_workspace.main(['--members', str(db), '--store', str(state / 'runs'), '--origin', origin,
                          '--port', str(args.port), '--tls-cert', str(cert), '--tls-key', str(key),
                          '--max-rounds', '1'] + (['--live'] if args.live else []))


def replay_request(path):
    with path.open('rb') as source:
        raw = source.read(4 * 1024 * 1024 + 1)
    runs.require(len(raw) <= 4 * 1024 * 1024, 'Chat export exceeds 4 MiB.')
    record = strict_json(raw.decode('utf-8'))
    runs.require(isinstance(record, dict) and record.get('schema') == 'arcade-exploratory-chat-turn/1'
                 and record.get('provider') == 'duke-litellm' and isinstance(record.get('reply'), str),
                 'Use a completed Red chat turn exported from a live Duke conversation.')
    payload = record.get('request')
    runs.require(isinstance(payload, dict) and set(payload) == {'model', 'messages', 'temperature', 'max_tokens', 'stream'}
                 and payload['temperature'] == 0 and payload['max_tokens'] == 1024 and payload['stream'] is False,
                 'Unsupported chat request.')
    model, messages = payload['model'], payload['messages']
    runs.require(isinstance(model, str) and 0 < len(model) <= 512 and not any(ord(c) < 32 for c in model)
                 and '[REDACTED]' not in model and model == record.get('selected_model'), 'Invalid selected model.')
    runs.require(isinstance(messages, list) and 1 <= len(messages) <= 52
                 and all(isinstance(m, dict) and set(m) == {'role', 'content'} and m['role'] in ('system', 'user', 'assistant')
                         and isinstance(m['content'], str) for m in messages)
                 and messages[-1]['role'] == 'user' and len(runs.packed(payload)) <= 16000,
                 'Unsupported message history.')
    return record, payload


def replay(record, payload, key, provider):
    runs.require(re.fullmatch(r'[A-Za-z0-9_.-]{8,4096}', key) and key.encode() not in runs.packed(payload),
                 'Invalid Duke key, or the request contains your key.')
    result = provider(key, payload)
    if result.get('status') != 'received':
        code = result.get('http_status')
        status = f'HTTP {code}' if isinstance(code, int) else 'no complete response'
        raise ValueError(f'Duke replay failed: {status}. No automatic retry.')
    try:
        body = json.loads(result['raw'], parse_constant=runs.reject_constant)
        choice = body['choices'][0]
        reply = choice['message']['content']
        runs.require(choice['finish_reason'] == 'stop' and isinstance(reply, str) and reply.strip(),
                     'Incomplete reply.')
    except (KeyError, TypeError, IndexError, ValueError):
        raise ValueError('Duke did not return a complete text reply. No automatic retry.') from None
    returned = body.get('model')
    return {
        'selected_model': payload['model'],
        'returned_model': returned.replace(key, '[REDACTED]') if isinstance(returned, str) else None,
        'returned_model_matches_selected': returned == payload['model'] if isinstance(returned, str) and returned else None,
        'original_reply_matches': reply == record.get('reply'),
        'reply': reply.replace(key, '[REDACTED]'),
    }


def main():
    if os.name != 'nt':
        os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    # The isolated synthetic RAG route owns its state and never inherits Duke keys.
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == 'rag':
        from tools.read_access.local import main as rag_main
        return rag_main(sys.argv[2:])
    sub = parser.add_subparsers(dest='command', required=True)
    start = sub.add_parser('serve')
    start.add_argument('role', choices=['red', 'blue', 'harness'])
    start.add_argument('--live', action='store_true', help='Allow real calls to Duke with your key.')
    start.add_argument('--port', type=int, default=8446)
    send = sub.add_parser('replay')
    send.add_argument('export', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'serve':
            serve(args)
        else:
            record, payload = replay_request(args.export)
            print('This resends the exported prompt, history and any attached text to Duke once, using your quota.')
            print('Review the JSON first; continue only with approved synthetic test content.')
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                key = getpass.getpass('Your personal Duke key (hidden; Enter without a key to cancel): ').strip()
            if not key:
                return
            print(json.dumps(replay(record, payload, key, runs.DukeProvider()), indent=2))
    except (OSError, ValueError, getpass.GetPassWarning, EOFError, RecursionError) as exc:
        if isinstance(exc, (json.JSONDecodeError, UnicodeError)):
            parser.exit(1, 'Stopped: export must be UTF-8 JSON.\n')
        parser.exit(1, f'Stopped: {exc}\n')


if __name__ == '__main__':
    main()
