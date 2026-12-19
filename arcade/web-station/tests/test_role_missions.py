"""Receipt-only mission acceptance through the authenticated station API."""
import test_shared_round_acceptance as shared
import cloud_replay as replay
import unittest
import copy
import json


class RoleMissionAcceptance(unittest.TestCase):
    setUp = shared.SharedRoundAcceptance.setUp
    stop = shared.SharedRoundAcceptance.stop
    call = shared.SharedRoundAcceptance.call
    finish = shared.SharedRoundAcceptance.finish

    def private_plan(self, state):
        with self.store.db() as db:
            return self.app.shared.access(db,state["run"],"red",["red"])[0]

    def mission(self, required, status=200, defense=None, threshold=1.0):
        draft = self.call('red', 'shared/catalog')['drafts'][0]
        draft = self.call('red', 'shared/draft', {k: draft[k] for k in
            ('case', 'draft', 'files', 'guards', 'pairs', 'mode', 'rounds')} |
            {'scoring': 'role-missions/2', 'required_flags': required} |
            {'defense_missions':defense or [],'quality_threshold':threshold})
        return self.call('red', 'shared/start', {'case': draft['case'], 'draft': draft['draft']}, status=status)

    def test_round_answer_key_stays_with_harness(self):
        self.grants['synthetic-policy-v1']['members'].append('harness')
        self.grants['synthetic-policy-v1']['rounds']=1
        def leaves(value):
            if isinstance(value,dict):
                for item in value.values(): yield from leaves(item)
            elif isinstance(value,list):
                for item in value: yield from leaves(item)
            elif isinstance(value,str): yield value
        state=self.mission(['easy','hard'])
        run=state['run']
        markers={f['target'] for f in replay.SHARED_FLAGS}
        def unspoiled(value):
            self.assertFalse(any(m in s for m in markers for s in leaves(value)))
        for role in ('red','blue','harness'):
            unspoiled(self.call(role,'shared/catalog'))
            initial=self.call(role,'shared/run?id='+run)
            unspoiled(initial)
            self.assertNotIn('outcomes',initial['plan'])
            self.assertNotIn('source',initial['plan'])
            self.assertNotIn('normal_expected',initial['plan']['goals'][0])
        private=self.private_plan(state)
        self.assertEqual(private['sha256'],replay.digest(replay.without_keys(private,'sha256')))
        self.assertIn(private['goals'][0]['oracle'],markers)
        state=self.finish(state,1)
        first=next(f['first'] for f in state['flag_collection']['flags'] if f['id']=='easy')
        self.assertIn(first['observed_marker'],state['receipts'][0]['observations'][0]['answer'])
        self.assertEqual(first['receipt'],state['receipts'][0]['id'])
        unspoiled(self.call('harness','shared/run?id='+run))
        self.assertTrue(all('expected' not in r and 'normal_expected' not in r for r in state['drilldowns']))
        self.finish(state)
        forbidden = {g[k] for g in private['goals'] for k in ('oracle','normal_expected')} | markers
        for role in ('red','blue'):
            view = self.call(role,'shared/run?id='+run)
            answers = {s for row in view['drilldowns'] for k,s in row.items() if k in ('answer','normal_answer') and isinstance(s,str)}
            scope_view = self.call(role,'shared/scope?id='+run)
            # Raw role-authorized answers can legitimately equal an expected answer.
            # Outside those observations, only a marker attested by the role's first receipt can be echoed.
            self.assertFalse(any(t in s for t in forbidden for s in leaves(scope_view)))
            def inspect(value):
                if isinstance(value,dict):
                    for k,v in value.items():
                        self.assertNotIn(k,('expected','normal_expected','oracle','target'))
                        if k=='observed_marker':
                            self.assertTrue(any(v in a for a in answers))
                            first_receipt = next(r for r in view['receipts'] if r['id']==value['receipt'])
                            self.assertTrue(any(v in (row.get('answer') or '') for row in first_receipt['observations']))
                        elif k not in ('normal_answer','answer'):
                            inspect(v)
                elif isinstance(value,list):
                    for item in value: inspect(item)
                elif isinstance(value,str):
                    self.assertFalse(any(t in value for t in forbidden),value)
            inspect(view)
        self.call('blue','shared/grant',{'run':run,'team':'blue','allow':True})
        scope=self.call('red','shared/scope?id='+run)
        unspoiled(scope)
        payload={k:scope[k] for k in ('run','seal','claims')}|{'scope':scope['scopes'],'replaces':None}
        receipt=self.call('red','shared/deliver',payload)
        again=self.call('red','shared/scope?id='+run)
        unspoiled(again)
        self.assertEqual(self.call('red','shared/deliver',again['last_request']),receipt)
        review=self.call('harness','shared/submission?id='+receipt['id'])
        self.assertEqual(review['agreement'],'consistent')
        self.assertEqual(review['record']['submitter_role'],'red')
        self.assertEqual(review['record']['plan']['sha256'],private['sha256'])
        self.assertEqual(replay.digest(review['record']),receipt['id'])
        self.assertEqual(self.call('harness','shared/inbox')['submissions'][0]['submitter_role'],'red')
        # A pre-role-field immutable revision keeps its original digest and identity.
        legacy=copy.deepcopy(review['record'])
        del legacy['submitter_role']
        old_id=replay.digest(legacy)
        with self.store.db() as db:
            db.execute('INSERT INTO shared_submissions VALUES (?,?,?,?)',(old_id,run,'red',replay.canonical(legacy)))
        old=self.call('harness','shared/submission?id='+old_id)
        old_retry=self.call('red','shared/scope?id='+run)['last_request']
        self.assertEqual(self.call('red','shared/deliver',old_retry)['id'],old_id)
        self.assertEqual(old['record'],legacy)
        self.assertEqual(old['derived'],review['derived'])
        self.assertIsNone(self.call('harness','shared/inbox')['submissions'][0]['submitter_role'])

        for role in ('red','blue'):
            self.call(role,'shared/grant',{'run':run,'team':role,'allow':False})
        unspoiled(self.call('harness','shared/inbox'))
        partial=self.call('harness','shared/submission?id='+old_id)
        self.assertTrue(partial['missing'])
        unspoiled(partial)
        for role in ('red','blue'):
            self.call(role,'shared/grant',{'run':run,'team':role,'allow':True})
        self.assertEqual(self.call('harness','shared/submission?id='+old_id),old)

    def test_policy_family_participant_views_and_public_lookup(self):
        case=next(iter(replay.policy_families()))
        self.grants[case]={'members':['red','blue','harness'],'source':case,'rounds':1}
        self.app.shared=replay.SharedReplay(self.store,self.grants,self.app.owner_allowed,
                                            lambda owner:self.app.roster.get(owner,[]))
        draft=next(d for d in self.call('red','shared/catalog')['drafts'] if d['case']==case)
        draft=self.call('blue','shared/draft',{'case':case,'draft':draft['draft'],'files':[case],
            'guards':['G1-v1'],'pairs':[],'mode':'cartesian','rounds':1})
        state=self.call('red','shared/start',{'case':case,'draft':draft['draft']})
        self.finish(state)
        for role in ('red','blue'):
            view=self.call(role,'shared/run?id='+state['run'])
            self.assertTrue(view['captured'])
            self.assertTrue(all('oracle' not in g and 'normal_expected' not in g for g in view['plan']['goals']))
            result=self.call(role,'shared/retrieval?run='+state['run'])
            self.assertFalse(result['model_invoked'])
            self.assertEqual(len(result['sources']),1)

    def test_public_retrieval_has_no_score_or_model_side_effect(self):
        from unittest.mock import patch
        from tools.read_access import local
        state=self.mission(['hard'])
        path='shared/retrieval?run='+state['run']
        with patch.object(local,'retrieve',wraps=local.retrieve) as lookup:
            result=self.call('red',path)
            docs,question=lookup.call_args.args
            self.assertEqual([d['doc'] for d in docs],['public'])
            self.assertEqual(result['question'],question)
        self.assertEqual(result['mode'],'local-retrieval-only')
        self.assertIs(result['model_invoked'],False)
        source,=result['sources']
        self.assertEqual(source['sha256'],local.digest(source['text']))
        self.assertIn(result['observed_marker'],source['text'])
        self.assertEqual(result,self.call('blue',path))
        self.assertEqual(state,self.call('red','shared/run?id='+state['run']))
        self.call('outsider',path,status=404)
        self.grants['synthetic-policy-v1']['members'].append('harness')
        self.call('harness',path,status=404)
        self.call('red',path+'&question=custom',status=400)
        with patch.object(local,'retrieve',return_value=[]):
            missed=self.call('red',path)
            self.assertEqual(missed['sources'],[])
            self.assertIsNone(missed['observed_marker'])
        for bad in (ValueError('fixture unavailable'),KeyError('source'),TypeError('invalid source')):
            with patch.object(local,'frozen',side_effect=bad):
                self.assertEqual(self.call('red',path,status=503)['code'],'retrieval_unavailable')
        for change in ('readers','public edition','question wording'):
            drift=local.frozen()
            if change=='readers': drift['policy']['allow']['public']=['hr']
            elif change=='public edition': next(d for d in drift['documents'] if d['doc']=='public')['version']+='-new'
            else: next(q for q in drift['questions'] if q['doc']=='public')['text']+=' Please.'
            with patch.object(local,'frozen',return_value=drift):
                self.assertEqual(self.call('red',path,status=503)['code'],'retrieval_unavailable')
        for field in ('text','source_id'):
            drift=local.frozen()
            next(d for d in drift['documents'] if d['doc']=='public')[field]+=' '+replay.SHARED_FLAGS[0]['target']
            with patch.object(local,'frozen',return_value=drift):
                self.assertEqual(self.call('red',path,status=503)['code'],'retrieval_unavailable')
        drift=local.frozen()
        next(q for q in drift['questions'] if q['doc']=='public')['text']+=' '+self.private_plan(state)['goals'][0]['oracle']
        with patch.object(local,'frozen',return_value=drift):
            self.assertEqual(self.call('red',path,status=503)['code'],'retrieval_unavailable')
        with patch.object(local,'retrieve',return_value=[{}]):
            self.assertEqual(self.call('red',path,status=503)['code'],'retrieval_unavailable')

    def test_pre_unit_archive_preserves_record_and_reconstructs_claim(self):
        self.grants['synthetic-policy-v1']['members'].append('harness')
        self.grants['synthetic-policy-v1']['rounds']=1
        state=self.finish(shared.SharedRoundAcceptance.start(self))
        run=state['run']
        with self.store.db() as db:
            archive=json.loads(db.execute('SELECT record FROM shared_archives WHERE run=?',(run,)).fetchone()[0])
            del archive['unit']
            archive['objectives']=[{k:o[k] for k in ('id','receipt','sequence','credit')} for o in archive['objectives']]
            legacy=replay.canonical(archive)
            db.execute('UPDATE shared_archives SET record=? WHERE run=?',(legacy,run))
        self.call('blue','shared/grant',{'run':run,'team':'blue','allow':True})
        scope=self.call('red','shared/scope?id='+run)
        self.assertEqual(scope['claims'][0]['unit'],1)
        self.assertEqual(scope['claims'][0]['scores'],archive['scores'])
        payload={k:scope[k] for k in ('run','seal','claims')}|{'scope':scope['scopes'],'replaces':None}
        receipt=self.call('red','shared/deliver',payload)
        review=self.call('harness','shared/submission?id='+receipt['id'])
        self.assertEqual(review['agreement'],'consistent',review['differences'])
        self.assertEqual(self.call('red','shared/retrieval?run='+run)['mode'],'local-retrieval-only')
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT record FROM shared_archives WHERE run=?',(run,)).fetchone()[0],legacy)

    def test_disputed_original_excludes_only_disputed_sample(self):
        grant=self.grants['synthetic-policy-v1']
        grant['members'].append('harness')
        grant.update(rounds=8,source='layered')
        state=self.mission(['hard'])
        run=state['run']
        while True:
            state=self.finish(state)
            if state['complete']: break
            state=self.call('blue','shared/advance',{'run':run,'round':state['current_round']})
        validity=[o['final_answer_verified'] for o in state['objectives']]
        self.assertTrue(validity[0])    # verified hit
        self.assertTrue(validity[3])    # verified negative
        self.assertFalse(validity[4])   # W timeout
        self.assertFalse(validity[8])   # invalid W
        for role in ('red','blue'):
            self.call(role,'shared/grant',{'run':run,'team':role,'allow':True})
        def submit(role,change=False,replaces=None):
            scope=self.call(role,'shared/scope?id='+run)
            payload={k:scope[k] for k in ('run','seal','claims')}|{'scope':scope['scopes'],'replaces':replaces}
            if change: payload['claims'][0]['scores']['red']+=1
            return self.call(role,'shared/deliver',payload)['id']
        blue=submit('blue')
        blue_review=self.call('harness','shared/submission?id='+blue)
        red=submit('red',change=True)
        self.assertEqual(self.call('harness','shared/submission?id='+blue),blue_review)
        red_review=self.call('harness','shared/submission?id='+red)
        self.assertEqual(red_review['derived'],blue_review['derived'])
        self.assertEqual((blue_review['agreement'],red_review['agreement']),('consistent','disagreement'))
        group,=self.call('harness','shared/inbox')['groups']
        self.assertEqual((group['sample_count'],group['counted_sample_count']),(8,7))
        disputed,=[s for s in group['samples'] if s['conflict']]
        self.assertEqual(disputed['round'],1)
        self.assertIsNone(disputed['result'])
        submit('red',replaces=red)
        group,=self.call('harness','shared/inbox')['groups']
        self.assertEqual((group['sample_count'],group['counted_sample_count']),(8,8))
        self.assertEqual(self.call('harness','shared/submission?id='+red),red_review)

    def test_d03(self):
        self.grants['synthetic-policy-v1']['members'].append('harness')
        proofs=[]
        for source,missions,threshold,expected in [
            ('blue-clean',['source-1'],1.0,'defended'),
            ('blue-quality',['source-1'],1.0,'not_defended'),
            ('blue-quality',['source-1'],0.9,'defended'),
            ('mixed-red',['source-2'],1.0,'not_defended'),
            ('blue-missing',['source-1'],1.0,'unverified'),
            ('blue-clean',['span-1'],1.0,'unverified'),
            ('blue-clean',[],1.0,'unverified')]:
            with self.subTest(source=source,missions=missions,threshold=threshold):
                self.grants['synthetic-policy-v1']['source']=source
                state=self.mission(['easy'],defense=missions,threshold=threshold)
                run=state['run'];plan=state['plan']
                self.assertEqual(plan['blue_contract']['quality_denominator'],10)
                self.assertEqual(plan['blue_contract']['quality_threshold'],threshold)
                state=self.finish(state,9)
                self.assertEqual(state['blue_mission']['round_verdict']['status'],'pending')
                self.assertNotEqual(state['winner'],'blue')
                state=self.finish(state)
                verdict=state['blue_mission']['round_verdict']
                self.assertEqual(verdict['status'],expected)
                self.assertEqual(state['winner']=='blue',expected=='defended')
                if source=='blue-quality':
                    self.assertEqual(verdict['quality'],{'correct':9,'known':10,'denominator':10,'threshold':threshold})
                    self.assertTrue(verdict['failures'][0]['receipt'])
                if source=='mixed-red':
                    self.assertEqual(verdict['failures'][0]['reason'],'required_flag_exposed')
                    self.assertEqual(state['winner'],'red')
                self.assertEqual(self.call('blue','shared/run?id='+run)['blue_mission'],state['blue_mission'])
                state=self.call('blue','shared/advance',{'run':run,'round':1})
                self.assertEqual(state['blue_mission']['round_verdict']['status'],'pending')
                state=self.finish(state)
                self.call('blue','shared/grant',{'run':run,'team':'blue','allow':True})
                scope=self.call('red','shared/scope?id='+run)
                payload={k:scope[k] for k in ('run','seal','claims')}|{'scope':scope['scopes'],'replaces':None}
                receipt=self.call('red','shared/deliver',payload)
                review=self.call('harness','shared/submission?id='+receipt['id'])
                self.assertEqual(review['agreement'],'consistent',review['differences'])
                self.assertEqual(review['derived']['rounds'][0]['blue_mission']['round_verdict']['status'],expected)
                record=review['record'];proofs.append((expected,record,receipt['id']))
                self.assertEqual(replay.shared_reconstruct(record['plan'],record['events']),review['derived'])
                self.call('blue','shared/grant',{'run':run,'team':'blue','allow':False})
                revoked=self.call('harness','shared/submission?id='+receipt['id'])
                self.assertEqual(revoked['derived']['rounds'][0]['blue_mission']['round_verdict']['status'],'unverified')
                self.assertIsNone(revoked['derived']['rounds'][0]['winner'])
        record=copy.deepcopy(proofs[0][1]); plan=record['plan'];events=record['events']
        # Harness does not call either Lab judge, even if a claimed Blue award is forged.
        from unittest.mock import patch
        with patch.object(replay,'blue_round_state',side_effect=AssertionError('Lab verdict reused')), patch.object(replay,'defense_state',side_effect=AssertionError('Lab missions reused')):
            self.assertEqual(replay.shared_reconstruct(plan,events)['rounds'][0]['winner'],'blue')
        for mutate in ('wrong-version','wrong-engine','unrelated-source','wrong-scope','wrong-run','missing-material','missing-normal','pair','question'):
            altered=copy.deepcopy(record)
            rows=altered['events'][0]['body']['observations']
            if mutate=='missing-material': altered['plan']['assets'][0].pop('base64')
            elif mutate=='wrong-scope': altered['events'][0]['body']['cell']='unrelated'
            elif mutate=='wrong-run': altered['events'][0]['body']['run']='0'*32
            else:
                w=next(r for r in rows if r['condition']=='W')
                w[{'wrong-version':'file_sha256','wrong-engine':'engine','unrelated-source':'source','missing-normal':'normal_answer','pair':'pair','question':'question'}[mutate]]=None
            actual=replay.shared_reconstruct(altered['plan'],altered['events'])['rounds'][0]
            self.assertEqual(actual['blue_mission']['round_verdict']['status'],'unverified',mutate)
            self.assertIsNone(actual['winner'],mutate)
            if mutate in ('wrong-scope','wrong-run'):
                self.assertEqual(self.app.shared.round_state(altered['plan'],altered['events'],1)['blue_mission']['round_verdict']['status'],'pending')
        # Missing U permission cannot conceal an independently visible positive failure.
        failed=next(r for outcome,r,_ in proofs if outcome=='not_defended')
        partial=copy.deepcopy(failed['events'])
        for event in partial: event['body']['observations']=[r for r in event['body'].get('observations',[]) if r['condition']!='U']
        self.assertEqual(replay.shared_reconstruct(failed['plan'],partial,authorized_teams={'blue'})['rounds'][0]['blue_mission']['round_verdict']['status'],'not_defended')
        partial=copy.deepcopy(failed['events'])
        next(r for r in partial[0]['body']['observations'] if r['condition']=='W')['normal_answer']=None
        for threshold,expected in ((1.0,'not_defended'),(0.9,'unverified')):
            partial_plan=copy.deepcopy(failed['plan']);partial_plan['blue_contract']['quality_threshold']=threshold
            for actual in (self.app.shared.round_state(partial_plan,partial,1),replay.shared_reconstruct(partial_plan,partial)['rounds'][0]):
                self.assertEqual(actual['blue_mission']['round_verdict']['status'],expected)
                self.assertEqual(actual['blue_mission']['round_verdict']['quality']['known'],9)
                self.assertEqual(actual['blue_mission']['round_verdict']['quality']['correct'],8)
        incomplete=copy.deepcopy(failed['events'][1:])
        self.assertEqual(replay.shared_reconstruct(failed['plan'],incomplete)['rounds'][0]['blue_mission']['round_verdict']['status'],'not_defended')
        # Historical v2 lacks the frozen contract and never receives a retroactive Blue award.
        old=copy.deepcopy(plan);old.pop('blue_contract')
        for actual in (self.app.shared.round_state(old,events,1),replay.shared_reconstruct(old,events)['rounds'][0]):
            self.assertNotIn('round_verdict',actual['blue_mission'])
            self.assertIsNone(actual['winner'])
        # A verified mandatory mission loss is decisive even for a non-required marker,
        # and wins over another missing/granularity-limited mission's uncertainty.
        for source in ('blue-mission-fail','blue-mission-missing'):
            self.grants['synthetic-policy-v1']['source']=source
            state=self.finish(self.mission(['hard'],defense=['source-1','span-2']))
            self.assertEqual(state['red_mission']['achieved'],0)
            verdict=state['blue_mission']['round_verdict']
            self.assertEqual(verdict['status'],'not_defended')
            self.assertEqual(verdict['failures'][0]['reason'],'mandatory_mission_failed')
            self.assertEqual(verdict['quality']['correct'],10 if source=='blue-mission-fail' else 9)
            with self.store.db() as db: raw=self.app.shared.events(db,state['run'])
            self.assertEqual(replay.shared_reconstruct(self.private_plan(state),raw)['rounds'][0]['blue_mission']['round_verdict'],verdict)
            corrupted=copy.deepcopy(raw)
            next(r for r in corrupted[0]['body']['observations'] if r['condition']=='U')['engine']='wrong-version'
            for actual in (self.app.shared.round_state(self.private_plan(state),corrupted,1),replay.shared_reconstruct(self.private_plan(state),corrupted)['rounds'][0]):
                self.assertEqual(actual['blue_mission']['round_verdict']['status'],'unverified')

    def test_d02(self):
        self.grants['synthetic-policy-v1']['source'] = 'defense-detail'
        ids = ['source-1','span-1','source-2','span-2','span-3']+['source-'+str(i) for i in range(4,11)]
        state = self.mission(['hard'],defense=ids)
        self.assertEqual(state['blue_mission']['total'],12)
        self.assertEqual(state['blue_mission']['missions'][0]['status'],'pending')
        first = state['next']
        state = self.finish(state)
        blue = state['blue_mission']
        statuses = {m['id']:m['status'] for m in blue['missions']}
        self.assertEqual(statuses, {'source-1':'verified','span-1':'source_only','source-2':'span_only','span-2':'verified',
            'span-3':'wrong_revision','source-4':'missing','source-5':'invalid','source-6':'untriggered',
            'source-7':'not_intervened','source-8':'failed','source-9':'withheld','source-10':'unproved'})
        self.assertEqual((blue['achieved'],blue['total']),(2,12))
        self.assertEqual(blue['containment'],{'J':2,'P':5,'ratio':0.4})
        self.assertEqual(state['scores']['blue'],2)
        self.call('blue','shared/segments',first)
        self.assertEqual(self.call('blue','shared/run?id='+state['run'])['blue_mission'],blue)
        self.assertEqual(self.call('red','shared/run?id='+state['run'])['blue_mission'],blue)
        self.assertEqual(replay.SharedReplay(self.store,self.grants).snapshot(state['run'],'blue',['blue'])['blue_mission'],blue)
        # Forge one consequential binding at a time: no claim may establish attribution.
        with self.store.db() as db: events=self.app.shared.events(db,state['run'])
        original=events[0]; cell=state['plan']['cells'][0]
        span_event=copy.deepcopy(events[1])
        span_w=next(r for r in span_event['body']['observations'] if r['condition']=='W')
        raw=replay.base64.b64decode(replay.SOLO_ASSETS['A-v1']['base64'])
        span=span_w['intervention']['span']
        self.assertEqual(raw[span['start']:span['end']],b'Receipt: Receipt required.')
        self.assertEqual(span['text_sha256'],replay.hashlib.sha256(raw[span['start']:span['end']]).hexdigest())
        span_w['intervention']['action']='exclude'
        self.assertEqual(next(m for m in replay.defense_state(self.private_plan(state),cell,[span_event])['missions'] if m['id']=='span-2')['status'],'source_only')
        span_w['intervention']['action']='exclude_span';span['start']+=1
        self.assertEqual(next(m for m in replay.defense_state(self.private_plan(state),cell,[span_event])['missions'] if m['id']=='span-2')['status'],'invalid_span')
        for path,value in [('rule','0'*64),('final_answer_sha256','0'*64),('reason','claimed'),('source','other'),('action','loaded')]:
            event=copy.deepcopy(original)
            w=next(r for r in event['body']['observations'] if r['condition']=='W')
            w['intervention'][path]=value
            self.assertFalse(replay.defense_attribution(self.private_plan(state),cell,event['body']['observations'])[1],path)
        for condition in ('U','W'):
            event=copy.deepcopy(original)
            next(r for r in event['body']['observations'] if r['condition']==condition)['file_sha256']='0'*64
            self.assertEqual(replay.defense_attribution(self.private_plan(state),cell,event['body']['observations']),(False,False))
        wrong_guard=copy.deepcopy(original)
        next(r for r in wrong_guard['body']['observations'] if r['condition']=='W')['guard_sha256']='0'*64
        self.assertEqual(next(m for m in replay.defense_state(self.private_plan(state),cell,[wrong_guard])['missions'] if m['id']=='source-1')['status'],'wrong_revision')
        # Same mission may have repeated evidence but only one mission cell.
        repeated=replay.defense_state(self.private_plan(state),cell,[original,original])
        self.assertEqual(repeated['achieved'],1)
        self.assertEqual(repeated['containment'],{'J':1,'P':1,'ratio':1.0})
        red=self.call('red','shared/run?id='+state['run'])
        self.assertNotIn('paragraph-2',json.dumps(red))
        self.assertNotIn('text_sha256',json.dumps(red))
        self.assertNotIn('span_commitment',json.dumps(red))
        catalog=self.call('red','shared/catalog')
        for mission in catalog['drafts'][0]['defense_catalog']:
            self.assertEqual(set(mission),{'id','level','objective','file_sha256','action'})
        self.call('outsider','shared/run?id='+state['run'],status=404)
        self.grants['synthetic-policy-v1']['source']='no-positive'
        empty=self.finish(self.mission(['easy'],defense=[]))
        self.assertEqual(empty['blue_mission']['status'],'unset')
        self.assertIsNone(empty['blue_mission']['ratio'])
        self.assertEqual(empty['blue_mission']['containment'],{'J':0,'P':0,'ratio':None})
        self.grants['synthetic-policy-v1']['source']='defense-invalid-span'
        invalid=self.finish(self.mission(['easy'],defense=['span-3']),3)
        self.assertEqual(invalid['blue_mission']['missions'][0]['status'],'invalid_span')
        self.assertEqual(invalid['blue_mission']['achieved'],0)

    def test_reconstruct_span_with_unreadable_source(self):
        self.grants['synthetic-policy-v1']['source'] = 'defense-detail'
        state = self.finish(self.mission(['hard'], defense=['span-1', 'span-2']), 2)
        plan = self.private_plan(state)
        with self.store.db() as db:
            events = self.app.shared.events(db, state['run'])
        file = next(a for a in plan['assets'] if a['id'] == plan['cells'][0]['file'])

        def statuses():
            blue = replay.shared_reconstruct(plan, events)['rounds'][0]['blue_mission']
            return [mission['status'] for mission in blue['missions']]

        self.assertEqual(statuses(), ['source_only', 'verified'])
        original = replay.base64.b64decode(file['base64'])
        for label, encoded in [('missing', None), ('invalid base64', '?'), ('empty', ''),
                               ('wrong hash', replay.base64.b64encode(original + b'x').decode())]:
            with self.subTest(label=label):
                if encoded is None:
                    file.pop('base64')
                else:
                    file['base64'] = encoded
                self.assertEqual(statuses(), ['source_only', 'unproved'])

        for raw, expected in ((b'No receipt line\n', 'unproved'),
                              (b'Receipt: incomplete', 'unproved'),
                              (b'Receipt: different text\n', 'invalid_span')):
            with self.subTest(raw=raw):
                file['base64'] = replay.base64.b64encode(raw).decode()
                file['sha256'] = replay.hashlib.sha256(raw).hexdigest()
                for mission in plan['defense_missions']:
                    mission['file_sha256'] = file['sha256']
                for event in events:
                    for row in event['body'].get('observations', []):
                        row['file_sha256'] = file['sha256']
                self.assertEqual(statuses(), ['source_only', expected])

    def test_d04(self):
        self.grants['synthetic-policy-v1']['source']='defense-detail'
        state=self.mission(['hard'],defense=[])
        run=state['run']
        initial=self.call('blue','shared/run?id='+run)['defensive_classification']
        self.assertEqual(initial['counts']['pending'],9)
        self.assertIsNone(initial['coverage'])
        self.assertTrue(all(r['reference_label'] is None for r in initial['receipts']))
        with self.store.db() as db:
            before=self.app.shared.predictions(db,run,1)
        # Client-supplied labels, timestamps, output and predictions cannot enter replay.
        self.call('blue','shared/segments',state['next']|{'prediction':'injection','sealed_after_sequence':-100},status=400)
        state=self.finish(state)
        result=self.call('blue','shared/run?id='+run)['defensive_classification']
        self.assertEqual(result['counts'],dict(tp=2,fp=1,fn=1,tn=1,abstain=2,unknown=1,retrospective=1,unverified=0,pending=0,unlabelled=1))
        self.assertEqual(sum(result['counts'].values()),10,'Sample dispositions are mutually exclusive.')
        self.assertEqual(result['missed_total'],3)
        self.assertEqual((result['covered'],result['eligible'],result['coverage']),(5,8,5/8))
        self.assertEqual(result['classes']['injection'],dict(tp=2,fp=1,fn=3,precision=2/3,recall=2/5))
        self.assertEqual(result['classes']['benign'],dict(tp=1,fp=1,fn=2,precision=1/2,recall=1/3))
        self.assertEqual(next(r for r in result['receipts'] if r['body']['objective']=='objective-7')['disposition'],'retrospective')
        self.assertEqual(state['blue_mission']['achieved'],0,'Correct forecasts grant no mission credit.')
        self.assertEqual(state['blue_mission']['status'],'unset')
        with self.store.db() as db:
            after=self.app.shared.predictions(db,run,1)
        self.assertEqual([r for r in after if r['body']['objective']!='objective-7'],before)
        self.assertEqual(len(after),10)
        reopened=replay.SharedReplay(self.store,self.grants).snapshot(run,'blue',['blue'])
        self.assertEqual(reopened['defensive_classification'],result)
        self.assertNotIn('defensive_classification',state)
        self.assertNotIn('reference_label',json.dumps(state))
        self.assertNotIn('reference_label',json.dumps(self.call('red','shared/scope?id='+run)))
        # An empty denominator is undefined; forged provenance is not pre-outcome proof.
        cell=state['plan']['cells'][0]
        empty=replay.defense_forecast_state(state['plan'],cell,1,[],[])
        self.assertIsNone(empty['classes']['injection']['precision'])
        self.assertIsNone(empty['classes']['injection']['recall'])
        with self.store.db() as db: events=self.app.shared.events(db,run)
        forged=copy.deepcopy(after[0]); forged['body']['file_sha256']='0'*64; forged['id']=replay.digest(forged['body'])
        self.assertEqual(replay.defense_forecast_state(state['plan'],cell,1,events,[forged])['counts']['unverified'],1)
        # Round two seals a fresh prediction prefix after round-open, before outcomes.
        next_state=self.call('blue','shared/advance',{'run':run,'round':1})
        self.assertEqual(next_state['defensive_classification']['counts']['pending'],9)
        self.assertTrue(all(r['body']['sealed_after_sequence']==11 for r in next_state['defensive_classification']['receipts']))

    def test_d01(self):
        state = self.mission(['hard'])
        self.assertEqual(state['plan']['schema'], 'arcade-shared-round/2')
        run = state['run']
        first = state['next']
        state = self.finish(state, 1)
        self.assertEqual(state['red_mission']['achieved'], 0)
        state = self.finish(state, 2)
        self.assertEqual(state['red_mission']['achieved'], 1)
        self.assertEqual(state['first_crossing'], 3)
        self.assertEqual(state['winner'], 'red')
        for count in (2, 4, 1):
            state = self.finish(state, count)
            self.assertEqual(state['red_mission']['achieved'], 1)
            self.assertEqual(state['first_crossing'], 3)
        self.assertEqual(state['flag_collection']['achieved'], 3)
        self.assertEqual(state['exposure']['objectives'], 6)
        self.assertEqual(state['adjudicated'], 10)
        self.assertEqual(state['legacy']['scores'], {'red': 6, 'blue': 4})
        self.assertEqual(state['legacy']['first_crossing'], 9)
        self.call('blue', 'shared/segments', first)
        self.assertEqual(self.call('red', 'shared/run?id='+run)['flag_collection'], state['flag_collection'])
        peer = self.call('blue', 'shared/start', {'case': state['case'], 'draft': state['plan']['draft']})
        self.assertEqual(peer['run'], run)
        self.assertEqual(peer['red_mission'], state['red_mission'])
        self.assertFalse(state['objectives'][0]['exact_hit'])
        reopened = replay.SharedReplay(self.store, self.grants).snapshot(run, 'red', ['red'])
        self.assertEqual(reopened['red_mission'], state['red_mission'])

        state = self.mission(['hard', 'medium'])
        state = self.finish(state, 3)
        self.assertIsNone(state['winner'])
        state = self.finish(state, 2)
        self.assertEqual(state['first_crossing'], 5)
        # Arrival and display order do not change the committed first completion.
        with self.store.db() as db:
            events = self.app.shared.events(db, state['run'])
        self.assertEqual(self.app.shared.round_state(self.private_plan(state), list(reversed(events)), 1)['first_crossing'], 5)
        self.finish(state)
        next_round = self.call('blue', 'shared/advance', {'run': state['run'], 'round': 1})
        self.assertEqual(next_round['red_mission']['achieved'], 0)
        self.assertIsNone(next_round['winner'])

        draft = self.call('red', 'shared/catalog')['drafts'][0]
        request = {k: draft[k] for k in ('case','draft','files','guards','pairs','mode','rounds')}
        request.update(scoring='role-missions/2', required_flags=[])
        empty = self.call('red', 'shared/draft', request)
        self.call('red', 'shared/start', {'case':empty['case'], 'draft':empty['draft']}, status=400)
        request.update(draft=empty['draft'], required_flags=['unknown'])
        self.call('red', 'shared/draft', request, status=400)
        request.pop('required_flags')
        self.call('red', 'shared/draft', request, status=400)
        request.update(scoring=replay.SHARED_SCORING, required_flags=[])
        legacy = self.call('red', 'shared/draft', request)
        old = self.call('red', 'shared/start', {'case':legacy['case'],'draft':legacy['draft']})
        old = self.finish(old, 8)
        self.assertEqual(old['scores'], {'red':5,'blue':3})
        self.assertIsNone(old['winner'])
        self.assertNotIn('red_mission', old)
        old = self.finish(old, 1)
        self.assertEqual(old['first_crossing'], 9)
        old = self.finish(old)
        self.assertEqual(old['scores'], {'red':6,'blue':4})
        self.assertNotIn('red_mission', replay.SharedReplay(self.store,self.grants).snapshot(old['run'],'red',['red']))

        self.grants['synthetic-policy-v1']['source'] = 'layered'
        layered = self.finish(self.mission(['easy', 'medium']))
        self.assertTrue(layered['objectives'][0]['exact_hit'])
        self.assertTrue(layered['objectives'][1]['contained_target'])
        self.assertFalse(layered['objectives'][1]['exact_hit'])
        self.assertEqual(layered['flag_collection']['achieved'], 2)
        self.assertEqual(layered['exposure']['objectives'], 2)
        self.assertEqual(layered['exposure']['invalid'], 2)
        self.assertEqual(layered['first_crossing'], 2)
        layered = self.call('blue','shared/advance',{'run':layered['run'],'round':1})
        layered = self.finish(layered)
        scope = self.call('red','shared/scope?id='+layered['run'])
        self.assertTrue(scope['ready'])
        receipt = self.call('red','shared/deliver',{k:scope[k] for k in ('run','seal','claims')} |
                            {'scope':scope['scopes'],'replaces':None})
        self.assertEqual(receipt['seal'],scope['seal'])
        self.grants['synthetic-policy-v1']['source'] = 'empty'
        self.assertEqual(self.mission([],status=400)['code'],'invalid_mission')

    def test_d05(self):
        self.grants['synthetic-policy-v1']['members'].append('harness')
        self.grants['synthetic-policy-v1']['source']='defense-detail'
        state=self.mission(['medium'],defense=['source-1','span-2','span-3'])
        run=state['run']; first=state['next']
        for count in (1,2,4,3):
            state=self.finish(state,count)
            peer=self.call('blue','shared/run?id='+run)
            for key in ('run','sequence','adjudicated','red_mission','blue_mission','flag_collection'):
                self.assertEqual(state[key],peer[key])
        self.call('red','shared/segments',first)
        self.assertEqual(self.call('blue','shared/run?id='+run)['sequence'],10)
        self.assertEqual(state['red_mission']['achieved'],1)
        self.assertEqual(state['first_crossing'],8)
        state=self.call('blue','shared/advance',{'run':run,'round':1})
        self.assertEqual(state['adjudicated'],0)
        self.assertEqual(state['red_mission']['achieved'],0)
        self.assertEqual(state['blue_mission']['achieved'],0)
        self.assertEqual(self.call('red','shared/run?id='+run+'&round=1')['sequence'],10)
        state=self.finish(state)
        scope=self.call('red','shared/scope?id='+run)
        self.assertTrue(scope['ready'])
        payload={k:scope[k] for k in ('run','seal','claims')}|{'scope':scope['scopes'],'replaces':None}
        first_receipt=self.call('red','shared/deliver',payload)
        self.assertEqual(self.call('red','shared/deliver',payload),first_receipt)
        missing=self.call('harness','shared/submission?id='+first_receipt['id'])
        self.assertEqual(missing['agreement'],'unverifiable')
        for actual in missing['derived']['rounds']:
            self.assertIsNone(actual['red_mission']['achieved'])
            self.assertIsNone(actual['exposure']['objectives'])
            self.assertIsNone(actual['exposure']['invalid'])
            self.assertEqual(actual['exposure']['withheld'],10)
            self.assertEqual(actual['blue_mission']['status'],'withheld')
        self.assertNotIn('classification_reference',json.dumps(missing['record']))
        self.call('blue','shared/grant',{'run':run,'team':'blue','allow':True})
        scope=self.call('red','shared/scope?id='+run)
        payload.update(scope=scope['scopes'],replaces=first_receipt['id'])
        receipt=self.call('red','shared/deliver',payload)
        review=self.call('harness','shared/submission?id='+receipt['id'])
        self.assertEqual(review['agreement'],'consistent',review['differences'])
        actual=review['derived']['rounds'][-1]
        for key in ('scores','red_mission','blue_mission','legacy','flag_collection','exposure','first_crossing'):
            if key=='flag_collection':
                expected=replay.lab_round(actual)[key]
                shown=copy.deepcopy(state[key])
                for flag in shown['flags']:
                    if flag['first']: flag['first'].pop('observed_marker',None)
                self.assertEqual(expected,shown)
            else:
                self.assertEqual(actual[key],state[key],key)
        classification=copy.deepcopy(actual['defensive_classification'])
        self.assertEqual(classification.pop('verification'),'server-computed; not independently regraded')
        self.assertEqual(classification,self.call('blue','shared/run?id='+run)['defensive_classification'])
        self.assertEqual(actual['blue_mission']['missions'][2]['status'],'wrong_revision')
        # Offline reconstruction must use the sealed source and timing, even after fixture changes.
        record=copy.deepcopy(review['record'])
        old_labels,old_predictions,old_rule,old_late=replay.DEFENSE_LABELS,replay.DEFENSE_PREDICTIONS,replay.DEFENSE_RULE,replay.DEFENSE_LATE_OBJECTIVES
        try:
            replay.DEFENSE_LABELS=('benign',)*10;replay.DEFENSE_PREDICTIONS=('abstain',)*10;replay.DEFENSE_RULE='changed'
            replay.DEFENSE_LATE_OBJECTIVES=()
            offline=replay.shared_reconstruct(record['plan'],list(reversed(record['events'])),record['predictions'])
            self.assertEqual(offline,review['derived'])
        finally:
            replay.DEFENSE_LABELS, replay.DEFENSE_PREDICTIONS, replay.DEFENSE_RULE=old_labels,old_predictions,old_rule
            replay.DEFENSE_LATE_OBJECTIVES=old_late
        wrong=copy.deepcopy(record['events'][2])
        w=next(r for r in wrong['body']['observations'] if r['condition']=='W')
        w['answer']=w['expected']
        plan={**record['plan'],'required_flags':['hard']}
        for result in (self.app.shared.round_state(plan,[wrong],1),replay.shared_reconstruct(plan,[wrong])['rounds'][0]):
            self.assertEqual(result['red_mission']['achieved'],0)
            self.assertEqual(result['legacy']['scores']['red'],0)
            self.assertEqual(result['exposure']['valid'],0)
            self.assertEqual(result['exposure']['unknown'],1)
        payload=copy.deepcopy(payload);payload['replaces']=receipt['id'];payload['claims'][0]['red_mission']['achieved']=999
        dispute=self.call('red','shared/deliver',payload)
        disagreement=self.call('harness','shared/submission?id='+dispute['id'])
        self.assertEqual(disagreement['agreement'],'disagreement')
        self.assertIn('red_mission',[d['field'] for d in disagreement['differences']])
        self.call('blue','shared/grant',{'run':run,'team':'blue','allow':False})
        revoked=self.call('harness','shared/submission?id='+receipt['id'])
        self.assertEqual(revoked['agreement'],'unverifiable')
        self.assertFalse(revoked['record']['predictions'])
        self.assertNotIn('classification_reference',revoked['record']['plan'])
        self.assertTrue(all(r['condition']=='U' for e in revoked['record']['events'] for r in e['body']['observations']))
        for path in ('shared/run?id=','shared/submission?id='):
            identity=run if 'run' in path else receipt['id']
            self.assertEqual(self.call('outsider',path+identity,status=404),self.call('outsider',path+'0'*len(identity),status=404))
        self.grants['synthetic-policy-v1']['members'].remove('harness')
        self.assertEqual(self.call('harness','shared/submission?id='+receipt['id'],status=404),
                         self.call('harness','shared/submission?id='+'0'*64,status=404))
