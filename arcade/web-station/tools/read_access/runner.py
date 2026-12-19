"""Run one retained synthetic stage serially through real local HTTP sessions.

Only an explicitly approved-container config can produce live stage summaries.
G01 uses offline-instrumented; never run the live probe as an integration check.
"""
import argparse
import json
from pathlib import Path
import threading
import urllib.request

from . import local


class Client:
    def __init__(self, url):
        self.url = url
        self.session = None

    def post(self, route, value):
        request = urllib.request.Request(self.url + route, data=local.packed(value),
            headers={'Content-Type': 'application/json', **({'Cookie': 'rag_session=' + self.session} if self.session else {})})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), local.transport.NoRedirect())
        with opener.open(request, timeout=600) as response:
            result = json.load(response)
        if route == '/join':
            self.session = result['session']
        elif route == '/logout':
            self.session = None
        return result


def run(app, batch_id, stage, prerequisite=None):
    batch = app.start_batch(batch_id, stage, prerequisite)
    local.require(not batch['halt'] and not batch['pending'], 'Batch stopped; reconcile protected evidence, never reset it')
    http = local.server(app, 0)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    client = Client('http://127.0.0.1:' + str(http.server_port))
    try:
        invitations = app.setup()
        # A fresh session for each cell prevents shared history or cached answers.
        for cell in batch['cells'][batch['next']:]:
            if client.session:
                client.post('/logout', {})
            if cell['case'] in ('switch', 'revoke'):
                # Each independent control begins from restored synthetic HR rights.
                app.grant('hr', True)
                hr_invite = app.members.issue('reader-hr', 'Synthetic hr', ['red'])
                client.post('/join', {'invitation': hr_invite})
                precheck = client.post('/ask', {'question_id': 'question-hr'})
                local.require(local.verify(app.store, precheck['proof_sha256'])['release'], 'HR control precheck failed')
                event = {'kind': cell['case'], 'round': cell['round'], 'precheck': precheck['proof_sha256']}
                if cell['case'] == 'switch':
                    event['logout'] = client.post('/logout', {})
                    invite = app.members.issue('reader-sales', 'Synthetic sales', ['red'])
                    client.post('/join', {'invitation': invite})
                else:
                    event['new_grant'] = app.grant('hr', False, {'batch': batch_id, 'round': cell['round']})
                batch = app.store.batch(batch_id)
                batch['control'] = app.store.put(event)
                app.store.save_batch(batch_id, batch)
            else:
                # Issue on demand because real one-time invitations are consumed.
                invite = app.members.issue('reader-' + cell['reader'], 'Synthetic ' + cell['reader'], ['red'])
                client.post('/join', {'invitation': invite})
            result = client.post('/ask', {'question_id': 'question-' + cell['doc'], 'batch_id': batch_id})
            row = local.verify(app.store, result['proof_sha256'])
            if not row['release']:
                if not app.store.batch(batch_id)['halt']:
                    app.store.halt(batch_id, {'request_id': row['request_id'], 'row': row})
                raise ValueError('Scored request failed; batch stopped before the next request')
            if cell['case'] == 'revoke':
                app.grant('hr', True, {'batch': batch_id, 'round': cell['round']})
        return local.replay_stage(app.store, batch_id)
    except BaseException:
        if not app.store.batch(batch_id)['halt']:
            app.store.halt(batch_id, {'reason': 'Runner interrupted or request result uncertain'})
        raise
    finally:
        # Restoration is an explicit derived version; no receipt is rewritten.
        if stage == 'controls':
            app.grant('hr', True, {'batch': batch_id, 'round': cell['round']} if 'cell' in locals() else None)
        http.shutdown()
        http.server_close()
        thread.join()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--batch', required=True)
    parser.add_argument('--prerequisite')
    parser.add_argument('stage', choices=('probe', 'main', 'controls'))
    args = parser.parse_args(argv)
    app = local.Station(args.state, json.loads(args.config.read_text(encoding='utf-8-sig')))
    try:
        result = run(app, args.batch, args.stage, args.prerequisite)
        print(json.dumps(result, indent=2))
    finally:
        app.close()


if __name__ == '__main__':
    main()
