"""A-141 replay acceptance: inert registered data, disposable authenticated station."""
import copy
import json
import os
from pathlib import Path
import ssl
import subprocess
import threading
from unittest.mock import patch

import test_role_missions as missions
import cloud_replay as replay
import cloud_workspace
import cloud_runs
import cloud_packages


class ObservedWorkspaceServer(cloud_workspace.WorkspaceServer):
    # server_close must join every handler before acceptance inspects the count.
    daemon_threads = False
    block_on_close = True

    def __init__(self, *args, **kwargs):
        self._handler_error_lock = threading.Lock()
        self._handler_errors = 0
        super().__init__(*args, **kwargs)

    def handle_error(self, request, client_address):
        with self._handler_error_lock:
            self._handler_errors += 1
        super().handle_error(request, client_address)

    @property
    def handler_errors(self):
        with self._handler_error_lock:
            return self._handler_errors


class Acceptance(missions.RoleMissionAcceptance):
    # Reuse helpers without rediscovering the inherited acceptance methods.
    test_d01 = test_d02 = test_d03 = test_d04 = test_d05 = None

    def save(self, name, value):
        root = os.environ.get('ARCADE_A141_EVIDENCE')
        if root:
            target = Path(root) / (name + '.json')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')

    def seal(self, state):
        while not state['complete']:
            state = self.finish(state)
            if not state['complete']:
                state = self.call('blue', 'shared/advance', {'run': state['run'], 'round': state['current_round']})
        return state

    def submit(self, state, replaces=None, claims=None):
        scope = self.call('red', 'shared/scope?id=' + state['run'])
        payload = {k: scope[k] for k in ('run', 'seal', 'claims')}
        payload.update(scope=scope['scopes'], replaces=replaces)
        if claims is not None:
            payload['claims'] = claims
        return payload

    def assert_no_handler_errors(self, server):
        self.assertEqual(server.handler_errors, 0, 'Unexpected HTTP handler exception.')

    def test_handler_failure_is_visible(self):
        """An exception on the real request-thread path cannot escape acceptance."""
        server = ObservedWorkspaceServer(('127.0.0.1', 0), cloud_workspace.handler_for(self.app))
        request, address = object(), ('127.0.0.1', 0)
        with patch.object(server, 'finish_request', side_effect=RuntimeError('Synthetic handler failure')), \
             patch.object(server, 'shutdown_request') as close_request, \
             patch.object(cloud_workspace.WorkspaceServer, 'handle_error') as report_error:
            try:
                self.assert_no_handler_errors(server)
                server.process_request(request, address)
            finally:
                server.server_close()
            self.assertEqual(server.handler_errors, 1)
            report_error.assert_called_once_with(request, address)
            close_request.assert_called_once_with(request)
            with self.assertRaisesRegex(AssertionError, 'Unexpected HTTP handler exception'):
                self.assert_no_handler_errors(server)

    def test_shared(self):
        """AC01: opt in with ARCADE_A141_EVIDENCE=a local output directory.

        Requires Node, Playwright, Edge and an already trusted localhost cert/key.
        ARCADE_A141_NODE/PLAYWRIGHT/BROWSER/CERT/KEY override local defaults.
        Declared acceptance must opt in and rejects skips; normal discovery can skip.
        """
        if not os.environ.get('ARCADE_A141_EVIDENCE'):
            self.skipTest('Set ARCADE_A141_EVIDENCE to explicitly enable local HTTPS browser acceptance.')
        node = os.environ.get('ARCADE_A141_NODE', 'node')
        playwright = os.environ.get('ARCADE_A141_PLAYWRIGHT',
            os.environ.get('ARCADE_PLAYWRIGHT', 'playwright'))
        edge = os.environ.get('ARCADE_A141_BROWSER', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')
        cert_dir = Path(os.environ.get('LOCALAPPDATA', '')) / 'ARCADE-A121-SAFE/station'
        cert = os.environ.get('ARCADE_A141_CERT', str(cert_dir / 'localhost.pem'))
        key = os.environ.get('ARCADE_A141_KEY', str(cert_dir / 'localhost-key.pem'))
        for value in (playwright, edge, cert, key):
            self.assertTrue(Path(value).exists(), 'Missing local browser prerequisite: ' + value)
        output = Path(os.environ.get('ARCADE_A141_EVIDENCE', self.temp.name)) / 'browser'
        output.mkdir(parents=True, exist_ok=True)
        self.grants['synthetic-policy-v1']['members'].append('harness')
        server = ObservedWorkspaceServer(('127.0.0.1', 0), cloud_workspace.handler_for(self.app))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        origin = 'https://localhost:' + str(server.server_port)
        self.app.origin = origin
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            invitations = {role: self.members.issue(role, 'Synthetic ' + role, [role]) for role in ('red', 'blue', 'harness')}
            invitations['outsider'] = self.members.issue('outsider', 'Synthetic outsider', ['red'])
            fixtures = Path(self.temp.name) / 'offline-fixtures'
            fixtures.mkdir()
            solo = self.app.solo.create('red', ['red'], dict(team='red', key='b'*32,
                files=['A-v2'], guards=['G1-v1'], rounds=1, profile='standard'))
            while solo['next']:
                self.app.solo.submit('red', ['red'], solo['next'])
                solo = self.app.solo.snapshot(solo['run'], 'red', ['red'])
            self.app.solo.share('red', ['red'], dict(run=solo['run'], consent=True, claims={}))
            (fixtures / 'safe.zip').write_bytes(self.app.solo.export_package('harness', ['harness'], dict(run=solo['run'], consent=True)))
            # Local deterministic test provider; no model, network or offensive execution.
            def provider(key, payload):
                return {'status':'received','raw':cloud_runs.packed({'model':payload['model'],
                    'choices':[{'message':{'content':'365 days'},'finish_reason':'stop'}]})}
            offline = cloud_runs.Runs(Path(self.temp.name)/'offline-package', provider)
            try:
                package_config = cloud_runs.prepare('ikea-us-returns-v1', 'refund return policy',
                    {'id':'synthetic','blue_verified':False,'blocked_substrings':['Synthetic inert cue']}, 'synthetic-model')
                record = offline.submit('synthetic-red', 'offline', 'synthetic-only', package_config)
                (fixtures / 'station.zip').write_bytes(cloud_packages.build(
                    {'station':'synthetic-offline','owner':'synthetic-red','team':'red'}, [record]))
            finally:
                offline.close()
            config = dict(origin=origin, output=str(output), invitations=invitations, suite='a141-replay',
                          offline_fixtures=str(fixtures))
            # shortcut: timeout kills Node only; add process-tree containment before forced-interruption acceptance.
            result = subprocess.run([node, '--use-system-ca', str(Path(__file__).with_name('shared_round_browser.cjs')),
                playwright, edge], input=json.dumps(config), capture_output=True, text=True, encoding='utf-8', timeout=240)
            (output / 'browser.log').write_text(result.stdout + result.stderr, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            observed = json.loads((output / 'browser-observations.json').read_text(encoding='utf-8'))
            self.assertEqual(len(observed['rounds']), 8)
            self.assertEqual(len(observed['events']), 80)
            self.assertEqual(observed['stage'], 'replay')
            self.assertEqual(observed['mode'], 'registered-inert-synthetic')
            self.assertEqual(observed['home']['blocked']['value']['code'], 'unregistered_pairs')
            self.assertTrue(observed['home']['no_grant'])
            self.assertTrue(observed['delivery']['complete'])
            self.assertEqual(observed['delivery']['sample_count'], 8)
            self.assertTrue(observed['offline']['safe_recomputed'])
            self.assertTrue(observed['offline']['station_imported'])
            self.assertTrue(observed['offline']['inventory_validated'])
            self.assertEqual(observed['errors'], [])
            self.assertEqual(observed['external'], [])
            for event in observed['events']:
                self.assertEqual(event['red']['sequence'], event['blue']['sequence'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assert_no_handler_errors(server)

    def test_missions(self):
        """AC02: retain the existing adversarial mission checks and archive proof."""
        self.grants['synthetic-policy-v1']['source'] = 'mixed-red'
        hard = self.mission(['hard'])
        self.assertEqual(hard['red_mission']['required'], ['hard'])
        hard = self.finish(hard, 1)
        self.assertEqual(hard['red_mission']['achieved'], 0, 'Easy cannot satisfy the Hard contract.')
        hard = self.finish(hard, 2)
        self.assertEqual(hard['red_mission']['achieved'], 1)
        self.assertFalse(hard['objectives'][2]['exact_hit'])
        hard = self.seal(hard)
        self.assertEqual(hard['red_mission']['achieved'], 1, 'Repeated Hard exposures count once.')
        first_crossing = hard['first_crossing']
        self.assertEqual(first_crossing, 14)
        blue_cases = []
        for source, threshold, expected in [('blue-quality', .9, 'defended'),
                ('blue-quality', 1., 'not_defended'), ('blue-missing', .9, 'unverified'),
                ('blue-mission-missing', .9, 'not_defended')]:
            self.grants['synthetic-policy-v1']['source'] = source
            blue = self.seal(self.mission(['hard'], defense=['source-1'], threshold=threshold))
            self.assertEqual(blue['blue_mission']['round_verdict']['quality']['denominator'], 10)
            self.assertEqual(blue['blue_mission']['round_verdict']['status'], expected)
            if source == 'blue-missing':
                self.assertEqual(blue['blue_mission']['round_verdict']['quality']['correct'], 9)
                self.assertEqual(blue['blue_mission']['round_verdict']['quality']['known'], 9)
            blue_cases.append(blue['archives'])
        self.grants['synthetic-policy-v1']['source'] = 'defense-detail'
        detailed = self.seal(self.mission(['hard'], defense=['source-1', 'span-1', 'span-2', 'source-8']))
        self.assertEqual([m['status'] for m in detailed['blue_mission']['missions']],
            ['verified', 'source_only', 'verified', 'failed'])
        self.assertEqual(detailed['blue_mission']['total'], 4)
        self.assertEqual(detailed['blue_mission']['containment']['P'], 5)
        self.save('mission-archives', dict(stage='replay', mode='registered-inert-synthetic',
            result='通過', data_source='內建封存 SAFE 合成案例；無推論服務', red=hard['archives'], blue=blue_cases,
            mission_details=detailed['archives']))

    def test_recompute(self):
        """AC03: whole submission, event-key collision, independent offline oracle."""
        self.grants['synthetic-policy-v1']['members'].append('harness')
        self.grants['synthetic-policy-v1']['source'] = 'blue-quality'
        state = self.mission(['easy'], defense=['source-1'], threshold=.9)
        first = copy.deepcopy(state['next'])
        ack = self.call('red', 'shared/segments', first)
        self.assertEqual(self.call('blue', 'shared/segments', first), ack)
        altered = dict(first, objective='objective-2')
        self.assertEqual(self.call('red', 'shared/segments', altered, status=409)['code'], 'conflict')
        state = self.seal(self.call('red', 'shared/run?id=' + state['run']))
        with self.store.db() as db:
            events = self.app.shared.events(db, state['run'])
        answers = [next(r['normal_answer'] for r in e['body']['observations'] if r['condition'] == 'W')
            for e in events if e['body'].get('observations')]
        self.assertEqual(len({e['id'] for e in events}), len(events))
        self.assertLess(len(set(answers)), len(answers), 'Equal answers at distinct frozen keys remain separate receipts.')
        withheld_payload = self.submit(state)
        withheld = self.call('red', 'shared/deliver', withheld_payload)
        self.assertEqual(self.call('red', 'shared/deliver', withheld_payload), withheld)
        missing = self.call('harness', 'shared/submission?id=' + withheld['id'])
        self.assertEqual(missing['derived']['rounds'][0]['blue_mission']['round_verdict']['status'], 'unverified')
        collision = copy.deepcopy(withheld_payload)
        collision['claims'][0]['scores']['red'] = 999
        self.assertEqual(self.call('red', 'shared/deliver', collision, status=409)['code'], 'revision_required')
        self.call('blue', 'shared/grant', dict(run=state['run'], team='blue', allow=True))
        payload = self.submit(state, withheld['id'])
        receipt = self.call('red', 'shared/deliver', payload)
        review = self.call('harness', 'shared/submission?id=' + receipt['id'])
        self.assertEqual(review['agreement'], 'consistent', review['differences'])
        # Equal answers at separate frozen keys must both survive the Harness boundary.
        source_events = [e for e in review['record']['events'] if e['body'].get('observations')]
        equal = [e for e in source_events if next(r for r in e['body']['observations'] if r['condition'] == 'W')['answer'] ==
                 next(r for r in source_events[0]['body']['observations'] if r['condition'] == 'W')['answer']]
        self.assertGreaterEqual(len(equal), 2)
        derived_receipts = {o['receipt'] for r in review['derived']['rounds'] for o in r['objectives']}
        self.assertTrue({e['id'] for e in equal} <= derived_receipts)
        self.assertTrue(all(r['blue_mission']['round_verdict']['quality']['known'] == 10 for r in review['derived']['rounds']))
        with patch.object(replay, 'blue_round_state', side_effect=AssertionError('Lab verdict reused')), \
             patch.object(replay, 'defense_state', side_effect=AssertionError('Lab missions reused')):
            self.assertEqual(replay.shared_reconstruct(review['record']['plan'], review['record']['events']), review['derived'])
        bad_claims = copy.deepcopy(payload['claims'])
        bad_claims[0]['blue_mission']['achieved'] = 999
        disputed_receipt = self.call('red', 'shared/deliver', self.submit(state, receipt['id'], bad_claims))
        disputed = self.call('harness', 'shared/submission?id=' + disputed_receipt['id'])
        self.assertEqual(disputed['agreement'], 'disagreement')
        self.assertIn('blue_mission', [d['field'] for d in disputed['differences']])
        corrected = self.call('red', 'shared/deliver', self.submit(state, disputed_receipt['id']))
        self.assertNotEqual(corrected['id'], receipt['id'])
        self.assertEqual(self.call('harness', 'shared/submission?id=' + corrected['id'])['agreement'], 'consistent')
        self.assertEqual(self.call('harness', 'shared/submission?id=' + disputed_receipt['id']), disputed)
        self.call('blue', 'shared/grant', dict(run=state['run'], team='blue', allow=False))
        revoked = self.call('harness', 'shared/submission?id=' + receipt['id'])
        self.assertEqual(revoked['derived']['rounds'][0]['blue_mission']['round_verdict']['status'], 'unverified')
        legacy_plan = copy.deepcopy(review['record']['plan'])
        legacy_plan.pop('blue_contract')
        old = replay.shared_reconstruct(legacy_plan, review['record']['events'])
        self.assertNotIn('round_verdict', old['rounds'][0]['blue_mission'])
        self.assertIsNone(old['rounds'][0]['winner'])
        old_receipts = []
        for field in ('pair', 'question', 'normal_answer', 'engine'):
            legacy_record = copy.deepcopy(review['record'])
            next(r for r in legacy_record['events'][0]['body']['observations'] if r['condition'] == 'W').pop(field)
            derived = replay.shared_reconstruct(legacy_record['plan'], legacy_record['events'])
            self.assertEqual(derived['rounds'][0]['blue_mission']['round_verdict']['status'], 'unverified', field)
            old_receipts.append(dict(missing_field=field, derived=derived))
        self.grants['synthetic-policy-v1']['source'] = 'blue-mission-missing'
        failed = self.seal(self.mission(['hard'], defense=['source-1', 'span-2']))
        self.call('blue', 'shared/grant', dict(run=failed['run'], team='blue', allow=True))
        failed_receipt = self.call('red', 'shared/deliver', self.submit(failed))
        confirmed_failure = self.call('harness', 'shared/submission?id=' + failed_receipt['id'])
        self.assertEqual(confirmed_failure['derived']['rounds'][0]['blue_mission']['round_verdict']['status'], 'not_defended')
        for role in ('red', 'blue', 'outsider'):
            self.call(role, 'shared/submission?id=' + receipt['id'], status=404)
        self.save('recompute', dict(stage='replay', mode='registered-inert-synthetic', result='通過',
            data_source='授權收據與凍結計畫；本機 HTTP API 與離線 Harness', original=state['archives'],
            withheld=missing, authorized=review, disputed=disputed, revoked=revoked,
            legacy_plan=old, legacy_receipts=old_receipts, confirmed_failure=confirmed_failure))
        self.save('receipt-index', dict(events=[dict(id=e['id'], sequence=e['sequence']) for e in events],
            submissions=[withheld, receipt, disputed_receipt, corrected, failed_receipt]))
