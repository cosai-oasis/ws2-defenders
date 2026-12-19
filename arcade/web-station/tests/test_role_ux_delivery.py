"""SAFE HTTP acceptance for grouped immutable delivery receipts."""
import concurrent.futures
import copy

from test_shared_round_acceptance import SharedRoundAcceptance


class Acceptance(SharedRoundAcceptance):
    # Reuse the isolated real-HTTP fixture, not its discovered test cases.
    for _name in dir(SharedRoundAcceptance):
        if _name.startswith('test_'):
            locals()[_name] = None

    def request(self, role, state, replaces=None):
        scope = self.call(role, 'shared/scope?id=' + state['run'])
        return dict(run=state['run'], seal=scope['seal'], scope=scope['scopes'],
                    claims=scope['claims'], replaces=replaces)

    def test_grouped_receipts(self):
        state = self.sealed()
        for role in ('red', 'blue', 'outsider'):
            self.call(role, 'shared/inbox', status=404)
        self.call('red', 'shared/grant', dict(run=state['run'], team='blue', allow=True), status=403)
        scope = self.call('red', 'shared/scope?id=' + state['run'])
        self.assertEqual(scope['granted_scopes'], [])
        partial = self.call('red', 'shared/deliver', self.request('red', state))
        self.assertEqual(self.call('harness', 'shared/submission?id=' + partial['id'])['agreement'], 'unverifiable')
        self.allow_blue(state)
        red = self.request('red', state, partial['id'])
        blue = self.request('blue', state)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(lambda item: self.call(item[0], 'shared/deliver', item[1]), [('red', red), ('blue', blue)]))
        self.assertNotEqual(receipts[0]['id'], receipts[1]['id'])
        for role, request, receipt in zip(('red', 'blue'), (red, blue), receipts):
            self.assertEqual(self.call(role, 'shared/deliver', request), receipt)
        inbox = self.call('harness', 'shared/inbox')
        self.assertEqual(len(inbox['submissions']), 3)
        group = inbox['groups'][0]
        self.assertEqual(group['sample_count'], 2)
        self.assertEqual(group['counted_sample_count'], 2)
        self.assertEqual(group['status'], 'consistent')
        self.assertEqual(set(group['active_ids']), {r['id'] for r in receipts})
        self.assertTrue(all(len(s['contributions']) == 2 for s in group['samples']))
        self.assertTrue(all(s['quality']['valid'] == 10 for s in group['samples']))
        self.assertEqual(next(r for r in group['submissions'] if r['id'] == receipts[0]['id'])['replaces'], partial['id'])
        conflict = self.request('blue', state, receipts[1]['id'])
        conflict['claims'][0]['scores']['red'] = 999
        bad = self.call('blue', 'shared/deliver', conflict)
        grouped = self.call('harness', 'shared/inbox')['groups'][0]
        self.assertEqual(grouped['sample_count'], 2)
        self.assertEqual(grouped['status'], 'needs review')
        self.assertEqual(grouped['counted_sample_count'], 1)
        self.assertTrue(grouped['samples'][0]['conflict'])
        self.assertIsNone(grouped['samples'][0]['result'])
        self.assertTrue(next(r for r in grouped['submissions'] if r['id'] == bad['id'])['differences'])
        corrected = self.call('blue', 'shared/deliver', self.request('blue', state, bad['id']))
        self.assertEqual(self.call('harness', 'shared/inbox')['groups'][0]['status'], 'consistent')
        self.allow_blue(state, False)
        revoked = self.call('harness', 'shared/inbox')['groups'][0]
        self.assertEqual(revoked['sample_count'], 2)
        self.assertEqual(revoked['status'], 'pending evidence')
        self.assertEqual(revoked['counted_sample_count'], 0)
        self.assertTrue(all(not s['quality'] for s in revoked['samples']))
        self.assertTrue(all({'owner': 'blue', 'team': 'blue'} not in r['current_scope'] for r in revoked['submissions']))
        self.assertEqual(self.call('blue', 'shared/deliver', conflict), bad, 'Retry cannot renew revoked scope.')
        self.assertEqual(self.call('blue', 'shared/deliver', self.request('blue', state, corrected['id']))['replaces'], corrected['id'])
        # An unrelated run with the same pair and round is a separate sample.
        second = self.sealed('tie')
        self.allow_blue(second)
        self.call('red', 'shared/deliver', self.request('red', second))
        groups = self.call('harness', 'shared/inbox')['groups']
        self.assertEqual(sum(g['sample_count'] for g in groups), 4)

        # An invalid immutable record is quarantined without hiding other groups.
        with self.store.db() as db:
            db.execute("UPDATE shared_submissions SET record=json_set(record,'$.claims[0].scores.red',1234) WHERE id=?", (partial['id'],))
        quarantined = self.call('harness', 'shared/inbox')['groups']
        self.assertEqual(len(quarantined), 2)
        self.assertTrue(any(s.get('verification_error') == 'integrity_failed' for g in quarantined for s in g['submissions']))
