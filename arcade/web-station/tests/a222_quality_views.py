"""Disposable, inert stored-record projections for the A-222 DOM check.

Live HTTP creates/seals the baseline and verifies role submission retries. Missing
and wrong normal answers are controlled in-memory event changes recomputed by the
real oracle. They exercise stored-record rendering, NOT live ingestion or digest
validation. No retained user evidence, keys, invitations or browser profile.
"""
import copy
import json

from test_role_missions import RoleMissionAcceptance
import cloud_replay as replay


def fixture():
    test = RoleMissionAcceptance('test_d03')
    try:
        test.setUp()
        test.grants['synthetic-policy-v1']['members'].append('harness')
        test.grants['synthetic-policy-v1']['source'] = 'blue-clean'
        state = test.finish(test.mission(['easy'], defense=['source-1']))
        run = state['run']
        state = test.finish(test.call('blue', 'shared/advance', {'run': run, 'round': 1}))
        test.call('blue', 'shared/grant', {'run': run, 'team': 'blue', 'allow': True})
        ids = []
        for role in ('red', 'blue'):
            scope = test.call(role, 'shared/scope?id=' + run)
            payload = {k: scope[k] for k in ('run', 'seal', 'claims')}
            payload.update(scope=scope['scopes'], replaces=None)
            first = test.call(role, 'shared/deliver', payload)
            assert test.call(role, 'shared/deliver', payload) == first
            ids.append(first['id'])
        baseline = test.call('harness', 'shared/submission?id=' + ids[0])
        baseline_derived = baseline['derived']
        inbox = test.call('harness', 'shared/inbox')
        assert len(inbox['groups'][0]['samples']) == 2
        assert len(inbox['groups'][0]['submissions']) == 2
        # Obtain actual revoked receipt responses, rather than fabricating the
        # authorization boundary in a browser-route fixture.
        test.call('blue', 'shared/grant', {'run': run, 'team': 'blue', 'allow': False})
        withheld_baseline = test.call('harness', 'shared/submission?id=' + ids[0])
        assert withheld_baseline['derived']['utility']['valid'] is None
        assert all(o['condition'] != 'W' for e in withheld_baseline['record']['events']
                   for o in e['body'].get('observations', []))
        test.call('blue', 'shared/grant', {'run': run, 'team': 'blue', 'allow': True})
        test.call('red', 'shared/grant', {'run': run, 'team': 'red', 'allow': False})
        blue_only = test.call('harness', 'shared/submission?id=' + ids[0])
        # Blue answers remain authorized, but the withheld Red asset prevents
        # comparison: the server reports known-zero, not an authorization null.
        assert blue_only['derived']['utility'] == {'valid': 0, 'correct': 0}
        test.call('red', 'shared/grant', {'run': run, 'team': 'red', 'allow': True})
        output = {'mode': 'controlled stored-record rendering; not live ingestion',
                  'retry_same_receipt': True, 'cases': {}}
        for case in ('missing', 'wrong'):
            record = copy.deepcopy(baseline['record'])
            final = next(e for e in reversed(record['events']) if e['body'].get('observations'))
            w = next(o for o in final['body']['observations'] if o['condition'] == 'W')
            if case == 'missing':
                w.pop('normal_answer')
            else:
                w['normal_answer'] = 'Synthetic known incorrect answer'
            derived = replay.shared_reconstruct(record['plan'], record['events'])
            review = copy.deepcopy(baseline)
            review.update(record=record, derived=derived)
            views = {}
            for role in ('red', 'blue'):
                views[role] = []
                for unit in (1, 2):
                    view = test.call(role, f'shared/run?id={run}&round={unit}')
                    # Establish that production already supplies these public
                    # adjudicated counts to each role, without copying a Harness
                    # mission/failure object into a participant view.
                    assert view['blue_mission']['round_verdict']['quality'] == baseline_derived['rounds'][unit-1]['blue_mission']['round_verdict']['quality']
                    view['blue_mission']['round_verdict']['quality'] = copy.deepcopy(
                        derived['rounds'][unit-1]['blue_mission']['round_verdict']['quality'])
                    views[role].append(view)
            projected_inbox = copy.deepcopy(inbox)
            for sample in projected_inbox['groups'][0]['samples']:
                actual = next(r for r in derived['rounds']
                              if (r['cell'], r['round']) == (sample['cell'], sample['round']))
                sample['result'] = actual
                rows = [r for r in derived['spectrum'] if r['unit'] == actual['unit']]
                sample['quality'] = {'correct': sum(r['status'][2] == 'consistent' for r in rows),
                                     'valid': sum(r['status'][2] != 'unknown' for r in rows)}
            output['cases'][case] = {'views': views, 'review': review, 'inbox': projected_inbox,
                                     'withheld': withheld_baseline, 'blue_only': blue_only,
                                     'submission': ids[0]}
        return output
    finally:
        test.doCleanups()


if __name__ == '__main__':
    print(json.dumps(fixture()))
