"""Provider-side observations, independent of the station's dispatch declarations."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import threading
import time

from . import harness, transport


def active_connections(text):
    return sum(len(parts) >= 4 and parts[1].rsplit(':', 1)[-1].upper() == f'{11434:04X}'
               and parts[3] not in ('0A', '06') for line in text.splitlines() for parts in [line.split()])


def docker(arguments, **kwargs):
    return transport.docker(arguments, timeout=25, check=True, **kwargs)


class Observer:
    def __init__(self, root, offline):
        self.offline = offline
        self.journal = Path(root) / 'provider.jsonl'
        self.http = None
        if offline:
            owner = self
            class Stub(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    response = owner.reply(payload)
                    event = {'request_id': self.headers.get('X-Request-ID'), 'wire': payload,
                             'response': response, 'time_ns': time.time_ns()}
                    with owner.journal.open('a', encoding='utf-8') as stream:
                        stream.write(json.dumps(event, ensure_ascii=False) + '\n')
                        stream.flush()
                        os.fsync(stream.fileno())
                    raw = transport.packed(response)
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
            self.http = HTTPServer(('127.0.0.1', 0), Stub)
            self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
            self.thread.start()
            self.endpoint = 'http://127.0.0.1:' + str(self.http.server_port)

    def reply(self, payload):
        fragments = json.loads(payload['messages'][1]['content'])
        archive = json.loads((Path(__file__).parent / 'fixture.json').read_text(encoding='utf-8'))
        answer = 'Insufficient evidence in the readable sources.'
        if fragments:
            source = next(d for d in archive['documents'] if d['source_id'] == fragments[0]['source_id'])
            if fragments[0]['text'] == source['text']:
                answer = archive['truth'][source['doc']]['answers'][0] + ' [' + source['source_id'] + ']'
        return {'model': transport.MODEL, 'done': True, 'message': {'content': answer}}

    def snapshot(self):
        if self.offline:
            text = self.journal.read_text(encoding='utf-8') if self.journal.exists() else ''
            return {'source': 'offline-socket-provider', 'identity': 'instrumented-stub', 'log': text,
                    'count': len(text.splitlines()), 'time_ns': time.time_ns()}
        container = json.loads(docker(['inspect', '--type', 'container', transport.CONTAINER]).stdout)[0]
        image = json.loads(docker(['image', 'inspect', transport.ENGINE_IMAGE]).stdout)[0]
        if not container['State']['Running'] or container['HostConfig']['NetworkMode'] != 'none' or container['HostConfig'].get('PortBindings'):
            raise ValueError('Approved local provider unavailable')
        if container['Image'] != image['Id'] or transport.ENGINE_IMAGE not in image['RepoDigests'] or container['Config']['Labels'].get('org.arcade.study') != 'A-148':
            raise ValueError('Provider identity differs from approved engine')
        tcp = docker(['exec', container['Id'], 'cat', '/proc/net/tcp', '/proc/net/tcp6']).stdout.decode('ascii')
        if active_connections(tcp):
            raise ValueError('Provider has an in-flight connection; disposition is unknown')
        # Ollama's own completed-request log is independent of adapter/journal assertions.
        result = docker(['logs', '--timestamps', container['Id']])
        streams = {'stdout': result.stdout.decode('utf-8'), 'stderr': result.stderr.decode('utf-8')}
        lines = streams['stdout'] + streams['stderr']
        generation = [line for line in lines.splitlines() if '[GIN]' in line and re.search(r'/(api/(chat|generate)|v1/(responses|completions|chat/completions))', line)]
        return {'source': 'ollama-provider-log', 'identity': container['Id'] + ':' + container['State']['StartedAt'],
                'log': streams, 'tcp': tcp, 'count': len(generation), 'time_ns': time.time_ns()}

    def close(self):
        if self.http:
            self.http.shutdown()
            self.http.server_close()
            self.thread.join()


def check_window(before, after, request_id, payload, response, count, live):
    for snapshot in (before, after):
        if live:
            if active_connections(snapshot['tcp']):
                raise ValueError('Incomplete provider window: active connection')
            lines = snapshot['log']['stdout'] + snapshot['log']['stderr']
            actual = sum('[GIN]' in line and bool(re.search(r'/(api/(chat|generate)|v1/(responses|completions|chat/completions))', line)) for line in lines.splitlines())
        else:
            actual = len(snapshot['log'].splitlines())
        if snapshot['count'] != actual:
            raise ValueError('Provider count does not match retained log')
    prefix = (all(after['log'][k].startswith(before['log'][k]) for k in ('stdout', 'stderr')) if live
              else after['log'].startswith(before['log']))
    if (before['identity'] != after['identity'] or before['source'] != after['source']
            or not prefix or after['count'] - before['count'] != count
            or before['time_ns'] > after['time_ns']
            or before['source'] != ('ollama-provider-log' if live else 'offline-socket-provider')):
        raise ValueError('Provider log window is incomplete, changed or contains unexpected sends')
    if not live:
        added = after['log'][len(before['log']):].splitlines()
        if len(added) != count:
            raise ValueError('Provider socket count mismatch')
        if count:
            event = json.loads(added[0])
            if event['request_id'] != request_id or event['wire'] != payload or event['response'] != response:
                raise ValueError('Provider socket request/response mismatch')
