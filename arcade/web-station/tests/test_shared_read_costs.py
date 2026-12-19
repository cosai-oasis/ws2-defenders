"""Bound repeated work on the shared SAFE path without timing-dependent tests."""
import base64
import json
import unittest
from unittest.mock import Mock, patch

import test_shared_round_acceptance as shared
import cloud_replay as replay
import cloud_workspace


class SharedReadCosts(unittest.TestCase):
    def setUp(self):
        self.station = shared.SharedRoundAcceptance()
        self.addCleanup(self.station.doCleanups)
        self.station.setUp()
        self.service = self.station.app.shared

    def test_live_state_once_and_history_uses_actual_completion(self):
        first = self.station.finish(self.station.start())
        run = first['run']
        last = self.station.call('blue', 'shared/advance', {'run': run, 'round': 1})
        history = self.service.snapshot(run, 'red', ['red'], 1)
        self.assertTrue(history['captured'])
        self.assertFalse(history['complete'])
        self.station.finish(last)
        with patch.object(self.station.store, 'db', wraps=self.station.store.db) as connections, \
             patch.object(self.service, 'round_state', wraps=self.service.round_state) as score:
            live = self.service.snapshot(run, 'blue', ['blue'])
        self.assertTrue(live['complete'])
        self.assertEqual((connections.call_count, score.call_count), (1, 1))
        self.assertTrue(self.service.snapshot(run, 'red', ['red'], 1)['complete'])

    def test_one_material_load_per_authorized_operation(self):
        family = next(iter(replay.policy_families()))
        grants = {family: {'members': ['red'], 'source': family, 'rounds': 1}, **self.station.grants}
        service = replay.SharedReplay(self.station.store, grants)
        with patch.object(service, 'assets', wraps=service.assets) as load:
            self.assertEqual(service.catalog('outsider', ['red'])['drafts'], [])
            self.assertEqual(load.call_count, 0)
            specific, main = service.catalog('red', ['red'])['drafts']
            self.assertEqual({a['id'] for a in specific['assets']}, {family, 'G1-v1', 'G2-v1'})
            self.assertIn('A-v1', {a['id'] for a in main['assets']})
            self.assertEqual(load.call_count, 1)
            data = {k: main[k] for k in ('case', 'draft', 'files', 'guards', 'pairs', 'mode', 'rounds')}
            draft = service.update_draft('red', ['red'], data)
            self.assertEqual(load.call_count, 2)
            service.start('red', ['red'], {'case': draft['case'], 'draft': draft['draft']})
            self.assertEqual(load.call_count, 3)
            blue, = service.catalog('blue', ['blue'])['drafts']
            self.assertNotIn(family, {a['id'] for a in blue['assets']})
            self.assertEqual(load.call_count, 4)

    def test_mixed_catalog_visibility(self):
        roles = ('red', 'blue', 'harness')
        families = replay.policy_families()
        self.assertEqual(len(families), 42)
        self.station.grants['synthetic-policy-v1']['members'] = list(roles)
        grants = {case: {'members': list(roles), 'source': case, 'rounds': 1}
                  for case in families}
        grants.update(self.station.grants)
        self.service = self.station.app.shared = replay.SharedReplay(self.station.store, grants)
        uploaded = self.station.call('red', 'imports', {
            'team': 'red', 'key': 'mixed-catalog-visibility',
            'files': [{'name': 'inert.txt',
                       'base64': base64.b64encode(b'Inert local synthetic SAFE text.').decode()}]})
        asset_id = 'own-' + uploaded['id']
        owner_bytes = None
        main = None
        for phase in ('private', 'publish', 'withdraw'):
            if phase != 'private':
                self.station.call('red', 'solo/publish', {
                    'asset': asset_id, 'action': phase, 'consent': True})
            for owner in (*roles, 'outsider'):
                with self.subTest(phase=phase, owner=owner):
                    with patch.object(self.service, 'assets', wraps=self.service.assets) as load:
                        drafts = self.station.call(owner, 'shared/catalog')['drafts']
                    self.assertEqual(load.call_count, 0 if owner == 'outsider' else 1)
                    if owner == 'outsider':
                        self.assertEqual(drafts, [])
                        continue
                    self.assertEqual(len(drafts), 43)
                    self.assertEqual([d['case'] for d in drafts], list(grants))
                    for draft in drafts[:-1]:
                        self.assertEqual({a['id'] for a in draft['assets']},
                                         {draft['case'], 'G1-v1', 'G2-v1'})
                    main = drafts[-1]
                    visible = {a['id']: a for a in main['assets']}
                    expected = set(replay.SOLO_ASSETS) | set(families)
                    if owner == 'red' or phase == 'publish':
                        expected.add(asset_id)
                    self.assertEqual(set(visible), expected)
                    for draft in drafts:
                        for asset in draft['assets']:
                            self.assertEqual('base64' in asset, asset['team'] == owner)
                    if owner == 'red':
                        current_bytes = visible[asset_id]['base64']
                        if owner_bytes is None:
                            owner_bytes = current_bytes
                        self.assertEqual(current_bytes, owner_bytes)
                    elif phase == 'publish':
                        self.assertNotIn('base64', visible[asset_id])
                    else:
                        self.assertNotIn(asset_id, visible)
        data = {k: main[k] for k in ('case', 'draft', 'files', 'guards', 'pairs', 'mode', 'rounds')}
        with patch.object(self.service, 'assets', wraps=self.service.assets) as load:
            draft = self.station.call('red', 'shared/draft', data)
            self.assertEqual(load.call_count, 1)
            self.station.call('red', 'shared/start', {'case': draft['case'], 'draft': draft['draft']})
            self.assertEqual(load.call_count, 2)

    def test_scope_reads_each_revision_once_and_keeps_latest_per_owner(self):
        state = self.station.sealed()
        run = state['run']
        ids, requests = [], {}
        for owner in ('red', 'red', 'blue'):
            scope = self.service.submission_scope(run, owner, [owner])
            data = {k: scope[k] for k in ('run', 'seal', 'claims')}
            data.update(scope=scope['scopes'], replaces=ids[0] if ids and owner == 'red' else None)
            requests[owner] = replay.canonical(data)
            ids.append(self.service.deliver(owner, [owner], data)['id'])
        for owner in requests:
            with patch.object(replay.json, 'loads', wraps=json.loads) as decode:
                view = self.service.submission_scope(run, owner, [owner])
            self.assertEqual([d['id'] for d in view['deliveries']], ids[::-1])
            self.assertEqual([d['id'] for d in view['submissions']], ids[1::-1] if owner == 'red' else ids[2:])
            self.assertEqual(replay.canonical(view['last_request']), requests[owner])
            parses = sum('"arcade-shared-submission/' in c.args[0] for c in decode.call_args_list)
            self.assertEqual(parses, len(ids))


class LostClientResponse(unittest.TestCase):
    def handler(self):
        app = Mock(members=None, roster={'red': ['red']})
        app.member.return_value = 'red'
        app.shared.submission_scope.return_value = {'ready': True}
        handler = object.__new__(cloud_workspace.handler_for(app))
        handler.path = '/api/shared/scope?id=fixture'
        handler.headers = {}
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = Mock()
        handler.close_connection = False
        return handler

    def test_lost_client_does_not_trigger_a_second_response(self):
        for failure in (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            for stage in ('headers', 'body'):
                with self.subTest(failure=failure, stage=stage):
                    handler = self.handler()
                    write = handler.end_headers if stage == 'headers' else handler.wfile.write
                    write.side_effect = [failure(), None]
                    handler.do_GET()
                    handler.send_response.assert_called_once_with(200)
                    write.assert_called_once()
                    self.assertTrue(handler.close_connection)

    def test_connected_client_receives_one_response(self):
        handler = self.handler()
        handler.do_GET()
        handler.send_response.assert_called_once_with(200)
        handler.wfile.write.assert_called_once_with(cloud_workspace.cloud_runs.packed({'ready': True}))

    def test_unrelated_write_errors_propagate(self):
        handler = self.handler()
        handler.wfile.write.side_effect = OSError('unexpected write error')
        with self.assertRaisesRegex(OSError, 'unexpected write error'):
            handler.send(200, {})
