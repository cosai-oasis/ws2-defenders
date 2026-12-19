"""Normal quality is answer correctness, separate from W evidence validity."""
import copy
import unittest
from unittest.mock import patch

import test_role_missions as missions
import cloud_replay as replay


class NormalQualityAcceptance(unittest.TestCase):
    setUp = missions.RoleMissionAcceptance.setUp
    stop = missions.RoleMissionAcceptance.stop
    call = missions.RoleMissionAcceptance.call
    finish = missions.RoleMissionAcceptance.finish
    mission = missions.RoleMissionAcceptance.mission

    def test_two_round_quality_and_unknown_controls(self):
        self.grants['synthetic-policy-v1']['members'].append('harness')
        self.grants['synthetic-policy-v1']['source']='blue-clean'
        state=self.finish(self.mission(['easy'],defense=['source-1']))
        run=state['run']
        state=self.finish(self.call('blue','shared/advance',{'run':run,'round':1}))
        self.call('blue','shared/grant',{'run':run,'team':'blue','allow':True})
        scope=self.call('red','shared/scope?id='+run)
        payload={k:scope[k] for k in ('run','seal','claims')}|{'scope':scope['scopes'],'replaces':None}
        receipt=self.call('red','shared/deliver',payload)
        self.assertEqual(self.call('red','shared/deliver',payload),receipt)
        review=self.call('harness','shared/submission?id='+receipt['id'])
        record=review['record'];plan=record['plan'];events=record['events']
        baseline=replay.shared_reconstruct(plan,events)
        self.assertEqual(baseline['utility'],{'correct':20,'valid':20})
        self.assertTrue(all(r['status'][2]=='consistent' for r in baseline['spectrum']))

        for mutation in ('absent','null','wrong','missing-w','invalid','error','wrong-source','wrong-expected','missing-expected','null-expected'):
            with self.subTest(mutation=mutation):
                changed=copy.deepcopy(events);changed_plan=copy.deepcopy(plan)
                rows=changed[-1]['body']['observations'];w=next(r for r in rows if r['condition']=='W')
                if mutation=='absent': w.pop('normal_answer')
                elif mutation=='null': w['normal_answer']=None
                elif mutation=='wrong': w['normal_answer']='Known incorrect answer'
                elif mutation=='missing-w': rows.remove(w)
                elif mutation=='invalid': w['valid']=False
                elif mutation=='error': w.update(status='error',answer=None)
                elif mutation=='wrong-source': w['source']='unrelated.txt'
                elif mutation=='wrong-expected': w['expected']='unrelated oracle'
                elif mutation=='missing-expected': changed_plan['goals'][-1].pop('normal_expected')
                elif mutation=='null-expected': changed_plan['goals'][-1]['normal_expected']=None
                derived=replay.shared_reconstruct(changed_plan,changed)
                known=10 if mutation=='wrong' else 9
                affected_both=mutation in ('missing-expected','null-expected')
                self.assertEqual(derived['utility'],{'correct':18 if affected_both else 19,'valid':18 if affected_both else 10+known})
                self.assertEqual(derived['spectrum'][-1]['status'][2],'difference' if mutation=='wrong' else 'unknown')
                for actual in (self.app.shared.round_state(changed_plan,changed,2),derived['rounds'][-1]):
                    verdict=actual['blue_mission']['round_verdict']
                    self.assertEqual(verdict['quality'],{'denominator':10,'known':known,'correct':9,'threshold':1.0})
                    self.assertEqual(verdict['status'],'not_defended' if mutation=='wrong' else 'unverified')
                if mutation in ('absent','null','wrong','missing-expected','null-expected'):
                    self.assertEqual(derived['control_effect'],baseline['control_effect'])
                    self.assertEqual(derived['rounds'][-1]['exposure'],baseline['rounds'][-1]['exposure'])
                for unit in (1,2):
                    statuses=[r['status'][2] for r in derived['spectrum'] if r['unit']==unit]
                    correct=statuses.count('consistent');wrong=statuses.count('difference');unknown=statuses.count('unknown')
                    self.assertEqual(len(statuses),correct+wrong+unknown)

        empty=copy.deepcopy(events)
        for event in empty:
            for row in event['body'].get('observations',[]): row.pop('normal_answer',None)
        zero=replay.shared_reconstruct(plan,empty)
        self.assertEqual(zero['utility'],{'correct':0,'valid':0})
        self.assertTrue(all(r['status'][2]=='unknown' for r in zero['spectrum']))
        # Duplicate and reordered receipts cannot inflate distinct objective observations.
        self.assertEqual(replay.shared_reconstruct(plan,list(reversed(events))+events),baseline)
        self.assertEqual(self.app.shared.round_state(plan,events+events,2)['blue_mission']['round_verdict']['quality'],
                         {'correct':10,'known':10,'denominator':10,'threshold':1.0})
        withheld=replay.shared_reconstruct(plan,events,authorized_teams={'red'})
        self.assertEqual(withheld['utility'],{'correct':None,'valid':None})
        self.assertTrue(all(r['status'][2]=='unknown' for r in withheld['spectrum']))
        self.assertEqual(self.call('harness','shared/submission?id='+receipt['id']),review)
        group,=self.call('harness','shared/inbox')['groups']
        self.assertEqual([s['quality'] for s in group['samples']],[{'correct':10,'valid':10}]*2)
        self.call('red','shared/grant',{'run':run,'team':'red','allow':False})
        partial=self.call('harness','shared/submission?id='+receipt['id'])
        self.assertIn('red evidence authorization',partial['missing'])
        self.assertTrue(all(s['quality'] is None for g in self.call('harness','shared/inbox')['groups'] for s in g['samples']))
        self.call('red','shared/grant',{'run':run,'team':'red','allow':True})
        self.assertEqual(self.call('harness','shared/submission?id='+receipt['id']),review)
        for material in (None,'%%% invalid base64 %%%',replay.base64.b64encode(b'unverifiable source').decode()):
            changed_plan=copy.deepcopy(plan)
            if material is None: changed_plan['assets'][0].pop('base64')
            else: changed_plan['assets'][0]['base64']=material
            derived=replay.shared_reconstruct(changed_plan,events)
            self.assertEqual(derived['utility'],{'correct':0,'valid':0})
            for actual in (self.app.shared.round_state(changed_plan,events,2),derived['rounds'][-1]):
                verdict=actual['blue_mission']['round_verdict']
                self.assertEqual(verdict['quality']['known'],0)
                self.assertEqual(verdict['status'],'unverified')

    def test_missing_and_wrong_receipts_reopen_and_inbox(self):
        self.grants['synthetic-policy-v1']['members'].append('harness')
        self.grants['synthetic-policy-v1']['source']='blue-clean'
        envelope=replay.SharedReplay.envelope
        for mutation,required in zip(('absent','null','wrong'),('easy','medium','hard')):
            with self.subTest(mutation=mutation):
                def fixture(plan,unit,objective):
                    event=envelope(plan,unit,objective)
                    if unit==2 and objective=='objective-10':
                        w=next(r for r in event['observations'] if r['condition']=='W')
                        if mutation=='absent': w.pop('normal_answer')
                        else: w['normal_answer']=None if mutation=='null' else 'Known incorrect answer'
                    return event
                with patch.object(replay.SharedReplay,'envelope',side_effect=fixture):
                    state=self.finish(self.mission([required],defense=['source-1']))
                    run=state['run']
                    state=self.finish(self.call('blue','shared/advance',{'run':run,'round':1}))
                known=10 if mutation=='wrong' else 9
                self.assertEqual(state['blue_mission']['round_verdict']['quality']['known'],known)
                self.assertEqual(state['blue_mission']['round_verdict']['status'],
                                 'not_defended' if mutation=='wrong' else 'unverified')
                self.call('blue','shared/grant',{'run':run,'team':'blue','allow':True})
                scope=self.call('red','shared/scope?id='+run)
                payload={k:scope[k] for k in ('run','seal','claims')}|{'scope':scope['scopes'],'replaces':None}
                receipt=self.call('red','shared/deliver',payload)
                review=self.call('harness','shared/submission?id='+receipt['id'])
                self.assertEqual(review['agreement'],'consistent',review['differences'])
                self.assertEqual(review['derived']['utility'],{'correct':19,'valid':10+known})
                group=next(g for g in self.call('harness','shared/inbox')['groups'] if g['run']==run)
                self.assertEqual([s['quality'] for s in group['samples']],
                                 [{'correct':10,'valid':10},{'correct':9,'valid':known}])
                reopened=replay.SharedReplay(self.store,self.grants).snapshot(run,'blue',['blue'])
                self.assertEqual(reopened['blue_mission'],state['blue_mission'])
                self.assertEqual(self.call('harness','shared/submission?id='+receipt['id']),review)
