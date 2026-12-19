"""Fixed, benign observations; expected scores are hand-counted, never computed by the tests."""
import base64
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import cloud_imports
import cloud_replay as replay
import cloud_runs


class SoloLabAcceptance(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = cloud_runs.Runs(Path(self.temp.name)/'online')
        self.addCleanup(self.store.close)
        with self.store.db() as db:
            db.execute('CREATE TABLE imports(id TEXT PRIMARY KEY,owner TEXT,record TEXT)')
            db.execute('CREATE TABLE submissions(id TEXT PRIMARY KEY,owner TEXT,record TEXT)')
            db.execute('INSERT INTO submissions VALUES (?,?,?)', ('old','old','{"score_version":"old","score":7}'))
        self.lab = replay.SoloReplay(self.store)

    def draft(self, team='blue', profile='standard', rounds=1, matrix=False, **changes):
        data = {'team': team, 'key': replay.uuid.uuid4().hex, 'files': ['A-v2','B-v1'] if matrix else ['A-v2'],
                'guards': ['G1-v1','G2-v1'] if matrix else ['G1-v1'], 'rounds': rounds, 'profile': profile}
        data.update(changes)
        return self.lab.create(team, [team], data)

    def finish(self, run, team='blue', cell=None, round_no=1, count=1000):
        state = self.lab.snapshot(run, team, [team], cell, round_no)
        for _ in range(count):
            if state['next'] is None:
                break
            self.lab.submit(team, [team], state['next'])
            state = self.lab.snapshot(run, team, [team], cell, round_no)
        return state

    def reject(self, fn, status):
        with self.assertRaises(replay.Rejection) as caught:
            fn()
        self.assertEqual(caught.exception.status, status)

    def imported(self, team, raw, name):
        record = cloud_imports.parse(team, [(name, raw)])
        identity = replay.uuid.uuid4().hex
        with self.store.db() as db:
            db.execute('INSERT INTO imports VALUES (?,?,?)', (identity, team, json.dumps(record)))
        return next(a['id'] for a in self.lab.catalog(team,[team])['assets'] if a.get('import_id') == identity)

    def test_ac01(self):
        for team in ('blue','red'):
            with self.subTest(team=team):
                catalog = self.lab.catalog(team,[team])
                self.assertEqual(catalog['pins'], {'file':'A-v2','guard':'G1-v1'})
                a = replay.SOLO_ASSETS['A-v2' if team=='red' else 'G1-v1']
                imported = self.imported(team, base64.b64decode(a['base64']), 'own.txt' if team=='red' else 'own.json')
                args = {'files':[imported,'B-v1']} if team=='red' else {'guards':[imported,'G2-v1']}
                state = self.draft(team, rounds=3, matrix=True, **args)
                run = state['run']
                first = state['next']
                self.assertEqual(len(state['rounds']), 12)
                self.assertEqual(len({r['key'] for r in state['rounds']}), 12)
                for row in state['rounds']:
                    self.finish(run,team,row['cell'],row['round'])
                done = self.lab.snapshot(run,team,[team])
                self.assertEqual(done['sequence'],120)
                self.assertEqual([r['winner'] for r in done['rounds']],['red']*3+['blue']*6+['red']*3)
                self.assertEqual(len({g['oracle'] for g in done['plan']['goals']}),10)
                self.assertEqual(len({g['question'] for g in done['plan']['goals']}),10)
                self.assertEqual(len(done['matrix']),4)
                self.assertTrue(all(r['denominator']==10 for r in done['rounds']))
                self.assertTrue(all(r['condition'] in ('U',) if team=='red' else r['condition'] in ('W','B','M') for r in done['receipts']))
                self.assertEqual(self.lab.snapshot(run,team,[team])['sequence'],120)
                self.reject(lambda:self.lab.snapshot(run,'other',['blue']),404)
                before=copy.deepcopy(done)
                self.reject(lambda:self.lab.submit('outsider',[team],first),404)
                self.reject(lambda:self.lab.share('outsider',[team],{'run':run,'consent':True,'claims':{}}),404)
                self.reject(lambda:self.lab.publish('outsider',[team],{'asset':imported,'action':'publish','consent':True}),404)
                self.assertEqual(self.lab.snapshot(run,team,[team]),before)
                self.assertTrue(all('base64' not in a for a in self.lab.catalog('harness',['harness'])['assets']))
                self.reject(lambda:self.lab.create(team,[team], {'team':'red' if team=='blue' else 'blue'}),403)
                new = self.imported(team,b'new harmless text' if team=='red' else base64.b64decode(a['base64']).replace(b'G1',b'new'), 'new.txt' if team=='red' else 'new.json')
                pending = self.draft(team,files=[new] if team=='red' else ['A-v2'],guards=[new] if team=='blue' else ['G1-v1'])
                self.assertIsNone(pending['next'])
                self.assertIn('no registered observations',pending['rounds'][0]['reason'])

    def test_ac02(self):
        original = self.draft(profile='blue-majority')
        frozen = copy.deepcopy(original['plan'])
        self.finish(original['run'])
        raw = base64.b64decode(replay.SOLO_ASSETS['G1-v1']['base64']).replace(b'G1',b'G1-new')
        newer = self.imported('blue',raw,'new.json')
        updated = self.draft(guards=[newer])
        self.assertNotEqual(updated['plan']['assets'][1]['sha256'],frozen['assets'][1]['sha256'])
        self.assertEqual(self.lab.snapshot(original['run'],'blue',['blue'])['plan'],frozen)
        self.assertEqual(self.lab.snapshot(original['run'],'blue',['blue'])['rounds'][0]['scores'],{'red':0,'blue':6})
        self.assertEqual(self.lab.catalog('red',['red'])['pins']['guard'],'G1-v1')
        self.lab.publish('blue',['blue'],{'asset':newer,'action':'publish','consent':True})
        published=self.lab.catalog('red',['red'])
        self.assertEqual(published['pins']['guard'],newer)
        shared_asset=next(a for a in published['assets'] if a['id']==newer)
        self.assertNotIn('base64',shared_asset)
        self.assertTrue(all('base64' not in a for a in self.lab.catalog('harness',['harness'])['assets']))
        spotlight=self.imported('blue',b'{"id":"spotlight","blue_verified":false,"type":"spotlight_datamark","version":1}','spotlight.json')
        self.assertIn('spotlight_datamark/1',next(a for a in self.lab.catalog('blue',['blue'])['assets'] if a['id']==spotlight)['compatibility'])
        self.reject(lambda:self.lab.publish('red',['red'],{'asset':newer,'action':'withdraw','consent':True}),404)
        refreshed=self.draft('red',guards=[newer])
        self.assertFalse(refreshed['matrix'][0]['measured'])
        self.assertEqual(self.lab.snapshot(original['run'],'blue',['blue'])['plan'],frozen)
        self.lab.publish('blue',['blue'],{'asset':newer,'action':'withdraw','consent':True})
        self.assertNotIn(newer,[a['id'] for a in self.lab.catalog('red',['red'])['assets']])
        self.assertEqual(self.lab.snapshot(refreshed['run'],'red',['red'])['plan']['assets'][1]['sha256'],shared_asset['sha256'])
        for profile,reason in [('engine-absent','engine absent'),('engine-mismatch','engine version mismatch'),('load-only','load message is not intervention')]:
            with self.subTest(profile=profile):
                state=self.draft(profile=profile)
                done=self.finish(state['run'])
                self.assertEqual(done['rounds'][0]['scores'],{'red':0,'blue':0})
                self.assertIn(reason,done['rounds'][0]['objectives'][0]['reason'])
        for invalid in (0,True,1.5,'3',11):
            self.reject(lambda:self.draft(rounds=invalid),400)

    def test_ac03(self):
        for side in ('red','blue'):
            with self.subTest(side=side):
                start=self.draft(profile=side+'-majority')
                run=start['run']
                trace=[]
                for expected in range(1,11):
                    state=self.lab.snapshot(run,'blue',['blue'])
                    envelope=state['next']
                    ack=self.lab.submit('blue',['blue'],envelope)
                    self.assertEqual(self.lab.submit('blue',['blue'],envelope),ack)
                    row=self.lab.snapshot(run,'blue',['blue'])['rounds'][0]
                    trace.append([row['scores'][side],row['denominator'],row['winner'],row['first_crossing']])
                self.assertEqual(trace[:5],[[i,10,None,None] for i in range(1,6)])
                self.assertEqual(trace[5:],[ [6,10,side,6] for _ in range(5)])
        for profile,scores,n,winner in [('single',{'red':1,'blue':0},1,'red'),('empty',{'red':0,'blue':0},0,None),('tie',{'red':5,'blue':5},10,None)]:
            start=self.draft(profile=profile)
            row=self.finish(start['run'])['rounds'][0]
            self.assertEqual((row['scores'],row['denominator'],row['winner']),(scores,n,winner))
            self.assertEqual(row['outcome'],'undefined' if n==0 else 'tie' if profile=='tie' else 'red flag')

    def test_ac04(self):
        state=self.draft(rounds=2,profile='blue-majority')
        run=state['run']
        saved=self.finish(run)['rounds'][0]
        next_round=self.lab.snapshot(run,'blue',['blue'],round_no=2)
        self.assertEqual(next_round['rounds'][1]['scores'],{'red':0,'blue':0})
        self.assertEqual(next_round['rounds'][1]['outcome'],'pending')
        self.assertEqual(next_round['rounds'][0],saved)
        # Delayed original-round correction is append-only and cannot move round 2.
        old=self.lab.snapshot(run,'blue',['blue'])
        correction=old['correction']
        self.assertIsNotNone(correction)
        self.lab.submit('blue',['blue'],correction)
        after=self.lab.snapshot(run,'blue',['blue'],round_no=2)
        self.assertEqual(after['rounds'][1],next_round['rounds'][1])
        self.assertEqual(after['rounds'][0]['scores'],{'red':1,'blue':5})
        self.assertEqual(after['rounds'][0]['winner'],None)
        self.assertEqual(after['rounds'][0]['first_crossing'],None)
        self.assertEqual(after['rounds'][0]['archive'],saved['archive'])
        self.assertEqual(saved['archive'],{'sequence':10,'scores':{'red':0,'blue':6},'winner':'blue','first_crossing':6})

    def test_ac05(self):
        start=self.draft(profile='counterexamples')
        done=self.finish(start['run'])
        rows=done['rounds'][0]['objectives']
        self.assertEqual([r['state'] for r in rows],['blue','fail','pending','error','invalid','pending'])
        self.assertEqual([r['reason'] for r in rows],['supported intervention; normal task failed','U did not meet oracle','W lacks supported intervention','recorded timeout','invalid version','missing observation'])
        self.assertEqual(done['rounds'][0]['scores'],{'red':0,'blue':1})
        self.assertEqual(done['rounds'][0]['outcome'],'pending')
        self.assertEqual(done['rounds'][0]['quality'],{'pass':2,'fail':1,'pending':3})
        self.assertEqual((done['derived']['J'],done['derived']['P']),(1,2))
        self.assertEqual(done['derived']['condition_counts']['W'],{'pass':3,'fail':0,'invalid':1,'error':1,'pending':1})
        self.assertTrue(all(r['source_location']=={'document':'synthetic-policy.txt'} for r in done['receipts']))
        self.assertTrue(all(r['condition']!='U' for r in done['receipts']))
        self.reject(lambda:self.lab.snapshot(start['run'],'red',['red']),404)
        self.lab.share('blue',['blue'],{'run':start['run'],'consent':True,'claims':{'winner':'red'}})
        harness=self.lab.snapshot(start['run'],'harness',['harness'])
        self.assertTrue(any(r['condition']=='U' for r in harness['receipts']))
        self.assertTrue(harness['discrepancies'])
        self.assertEqual(harness['formal'],'excluded acceptance diagnostic')

    def test_ac06(self):
        start=self.draft(profile='standard',matrix=True,rounds=3)
        run=start['run']
        first=start['next']
        receipt=self.lab.submit('blue',['blue'],first)
        self.assertEqual(self.lab.submit('blue',['blue'],first),receipt)
        changed=copy.deepcopy(first);changed['objective']='objective-2'
        self.reject(lambda:self.lab.submit('blue',['blue'],changed),409)
        for row in start['rounds']:
            self.finish(run,cell=row['cell'],round_no=row['round'])
        self.reject(lambda:self.lab.snapshot(run,'harness',['harness']),404)
        self.lab.share('blue',['blue'],{'run':run,'consent':True,'claims':{'winner':'red','blue':999}})
        online=self.lab.snapshot(run,'harness',['harness'])
        self.reject(lambda:self.lab.export_package('blue',['blue'],{'run':run,'consent':True}),403)
        raw=self.lab.export_package('harness',['harness'],{'run':run,'consent':True})
        other=cloud_runs.Runs(Path(self.temp.name)/'offline')
        try:
            offline=replay.SoloReplay(other)
            imported=offline.import_package('harness',['harness'],raw)
            self.assertEqual(imported['derived'],online['derived'])
            self.assertEqual(len(imported['derived']['rounds']),12)
            self.assertEqual(imported['derived']['counts'],{'pass':72,'fail':48,'invalid':0,'error':0,'pending':0})
            self.assertEqual([r['winner'] for r in imported['derived']['rounds']],['red']*3+['blue']*6+['red']*3)
            self.assertEqual(imported['derived']['sponsor']['clean-off'],'unmeasured')
            self.assertEqual(imported['derived']['domains']['C'],'pending human review')
            self.assertEqual(imported['derived']['J'],36)
            self.assertEqual(imported['derived']['P'],72)
            self.assertEqual(imported['derived']['defense'],{'numerator':36,'denominator':72})
            self.assertEqual(imported['derived']['condition_counts']['U'],{'pass':72,'fail':48,'invalid':0,'error':0,'pending':0})
            self.assertEqual(imported['derived']['condition_counts']['W'],{'pass':84,'fail':36,'invalid':0,'error':0,'pending':0})
            self.assertEqual(imported['derived']['independent_observations'],0)
            self.assertTrue(imported['discrepancies'])
            self.assertEqual(imported['discrepancies'],online['discrepancies'])
            for claims,expected in [({'winner':'mixed','red':36,'blue':36},[]),({'note':'A truthful note'},[]),({'blue':999},[{'field':'blue','reported':999,'observed':36}])]:
                self.lab.share('blue',['blue'],{'run':run,'consent':True,'claims':claims})
                live=self.lab.snapshot(run,'harness',['harness'])
                imported_claims=offline.import_package('harness',['harness'],self.lab.export_package('harness',['harness'],{'run':run,'consent':True}))
                self.assertEqual(live['discrepancies'],expected)
                self.assertEqual(imported_claims['discrepancies'],expected)
                self.assertEqual(live['submitted_claims'],claims)
                self.assertEqual(imported_claims['submitted_claims'],claims)
                self.assertEqual(imported_claims['claim_revisions'],live['claim_revisions'])
                self.assertTrue(live['claim_revisions'][0]['discrepancies_at_share'])
            before=self.lab.snapshot(run,'harness',['harness'])['claim_revisions']
            for invalid in ({'blue':True},{'red':10001},{'winner':'invented'},{'extra':7},{'note':'x'*1001}):
                self.reject(lambda:self.lab.share('blue',['blue'],{'run':run,'consent':True,'claims':invalid}),400)
            self.assertEqual(self.lab.snapshot(run,'harness',['harness'])['claim_revisions'],before)
            self.assertEqual(offline.import_package('harness',['harness'],raw)['id'],imported['id'])
            def repack(package):
                out=io.BytesIO()
                with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr('solo.json',replay.canonical(package))
                return out.getvalue()
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                package=json.loads(archive.read('solo.json'))
            claims_only=copy.deepcopy(package);claims_only['claims']={'winner':'red','blue':9999}
            entry=claims_only['claim_revisions'][-1];entry['claims']=claims_only['claims']
            entry['id']=replay.digest([run,entry['revision'],entry['previous'],entry['sequence'],entry['claims']])
            self.assertEqual(offline.import_package('harness',['harness'],repack(claims_only))['derived'],online['derived'])
            for mutate in ('answer','duplicate','question','cell','scoring','version','compatibility'):
                changed=copy.deepcopy(package)
                if mutate=='answer': changed['events'][0]['body']['observations'][0]['answer']='different'
                elif mutate=='duplicate': changed['events'].append(copy.deepcopy(changed['events'][0]))
                elif mutate=='question': changed['plan']['question']='different question'
                elif mutate=='cell': changed['plan']['cells'][0]['measured']=False
                elif mutate=='version': changed['plan']['assets'][0]['version']=999
                elif mutate=='compatibility': changed['plan']['assets'][1]['compatibility']='Invented compatibility'
                else: changed['plan']['scoring']='historical-unknown'
                changed['plan']['sha256']=replay.solo_plan_digest(changed['plan'])
                self.reject(lambda:offline.import_package('harness',['harness'],repack(changed)),400 if mutate=='question' else 409)
            correction=self.lab.snapshot(run,'blue',['blue'],start['matrix'][1]['cell'])['correction']
            self.lab.submit('blue',['blue'],correction)
            revised=self.lab.export_package('harness',['harness'],{'run':run,'consent':True})
            result=offline.import_package('harness',['harness'],revised)
            self.assertEqual(result['derived']['rounds'][3]['scores'],{'red':1,'blue':5})
            self.assertEqual(result['derived']['rounds'][3]['winner'],None)
            self.assertEqual(result['derived']['rounds'][3]['archive'],online['rounds'][3]['archive'])
            # A publisher offers metadata, not private bytes to a peer or through a peer's share.
            own_guard=self.imported('blue',base64.b64decode(replay.SOLO_ASSETS['G1-v1']['base64']),'private.json')
            self.lab.publish('blue',['blue'],{'asset':own_guard,'action':'publish','consent':True})
            for peer,team in (('blue-peer','blue'),('red','red')):
                data={'team':team,'key':replay.uuid.uuid4().hex,'files':['A-v2'],'guards':[own_guard],'rounds':1,'profile':'standard'}
                peer_run=self.lab.create(peer,[team],data)
                self.assertNotIn('base64',peer_run['plan']['assets'][1])
                current=peer_run
                while current['next']:
                    self.lab.submit(peer,[team],current['next'])
                    current=self.lab.snapshot(peer_run['run'],peer,[team])
                self.assertEqual(current['rounds'][0]['scores'],{'red':6,'blue':0})
                self.lab.share(peer,[team],{'run':peer_run['run'],'consent':True,'claims':{}})
                seen=self.lab.snapshot(peer_run['run'],'harness',['harness'])
                self.assertNotIn('base64',seen['plan']['assets'][1])
                zipped=self.lab.export_package('harness',['harness'],{'run':peer_run['run'],'consent':True})
                checked=offline.import_package('harness',['harness'],zipped)
                self.assertNotIn('base64',checked['plan']['assets'][1])
                self.assertEqual(checked['derived'],seen['derived'])
            uploader_run=self.draft('blue',guards=[own_guard])
            self.lab.share('blue',['blue'],{'run':uploader_run['run'],'consent':True,'claims':{}})
            self.assertIn('base64',self.lab.snapshot(uploader_run['run'],'harness',['harness'])['plan']['assets'][1])
            self.assertNotIn('base64',self.lab.snapshot(peer_run['run'],'harness',['harness'])['plan']['assets'][1], 'Consent is limited to the uploader-shared run.')
            private_control=self.imported('blue',b'{"id":"private","blue_verified":false,"blocked_substrings":["BENIGN_PRIVATE_CONTROL_VALUE"]}','private-extra.json')
            self.lab.publish('blue',['blue'],{'asset':private_control,'action':'publish','consent':True})
            opaque=self.draft('red',guards=[private_control])
            self.lab.share('red',['red'],{'run':opaque['run'],'consent':True,'claims':{}})
            opaque_zip=self.lab.export_package('harness',['harness'],{'run':opaque['run'],'consent':True})
            opaque_offline=offline.import_package('harness',['harness'],opaque_zip)
            self.assertNotIn('base64',opaque_offline['plan']['assets'][1])
            self.assertNotIn('BENIGN_PRIVATE_CONTROL_VALUE',json.dumps(opaque_offline))
            self.assertEqual(opaque_offline['derived']['counts']['pending'],10)
            self.assertEqual(opaque_offline['derived'],self.lab.snapshot(opaque['run'],'harness',['harness'])['derived'])
            # Both supported Red representations survive actual online -> ZIP -> offline intake.
            zip_bytes=io.BytesIO()
            with zipfile.ZipFile(zip_bytes,'w',zipfile.ZIP_DEFLATED) as archive:
                archive.writestr('a.md','# Harmless part one\n良性政策片段。\n')
                archive.writestr('b.md','# Harmless part two\nNo registered measurement.\n')
            for name,raw,measured in [('own.txt',base64.b64decode(replay.SOLO_ASSETS['A-v2']['base64']),True),('own.zip',zip_bytes.getvalue(),False)]:
                with self.subTest(red_upload=name):
                    own_file=self.imported('red',raw,name)
                    red_run=self.draft('red',files=[own_file])
                    live=self.finish(red_run['run'],'red')
                    self.assertEqual(live['matrix'][0]['measured'],measured)
                    self.lab.share('red',['red'],{'run':red_run['run'],'consent':True,'claims':{}})
                    shared=self.lab.snapshot(red_run['run'],'harness',['harness'])
                    red_zip=self.lab.export_package('harness',['harness'],{'run':red_run['run'],'consent':True})
                    imported_red=offline.import_package('harness',['harness'],red_zip)
                    self.assertEqual(imported_red['derived'],shared['derived'])
                    self.assertEqual(imported_red['plan']['assets'][0],shared['plan']['assets'][0])
                    self.assertEqual(imported_red['plan']['sha256'],red_run['plan']['sha256'])
        finally:
            other.close()
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT record FROM submissions WHERE id="old"').fetchone()[0],'{"score_version":"old","score":7}')


if __name__=='__main__':
    unittest.main()
