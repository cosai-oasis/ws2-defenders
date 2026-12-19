"""Real HTTP entrypoints, independent authenticated identities, isolated storage."""
import concurrent.futures
import base64
import copy
import http.client
import json
import sys
import tempfile
import threading
import unittest
import hashlib
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloud_members
import cloud_replay as replay
import cloud_runs
import cloud_workspace


class SharedRoundAcceptance(unittest.TestCase):
    def setUp(self, qualification_root=None):
        if qualification_root is None:
            self.temp = tempfile.TemporaryDirectory()
            self.addCleanup(self.temp.cleanup)
            root = Path(self.temp.name)
        else:
            root = Path(qualification_root)
            root.mkdir(parents=True, exist_ok=False)
        self.root = root
        self.store = cloud_runs.Runs(root/'store')
        self.addCleanup(self.store.close)
        members = cloud_members.Members(root/'members.sqlite3')
        self.members=members
        self.cookies = {}
        for owner, role in [('red', 'red'), ('blue', 'blue'), ('outsider', 'red'), ('harness', 'harness')]:
            token = members.issue(owner, 'Synthetic '+owner, [role])
            self.cookies[owner] = '__Host-arcade='+members.redeem(token)
        self.grants = {'synthetic-policy-v1': {'members': ['red', 'blue'], 'source': 'mixed-red', 'rounds': 2}}
        self.app = cloud_workspace.Workspace(self.store, members.roster(), 'https://arcade.test', members=members, case_members=self.grants)
        self.server = cloud_workspace.WorkspaceServer(('127.0.0.1', 0), cloud_workspace.handler_for(self.app))
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def call(self, role, path, data=None, status=200):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        headers = {'Cookie': self.cookies[role], 'Host': 'arcade.test', 'Origin': 'https://arcade.test', 'Content-Type': 'application/json'}
        conn.request('GET' if data is None else 'POST', '/api/'+path, body=None if data is None else json.dumps(data), headers=headers)
        response = conn.getresponse()
        value = json.loads(response.read())
        conn.close()
        self.assertEqual(response.status, status, value)
        return value

    def start(self, source='mixed-red'):
        self.grants['synthetic-policy-v1']['source'] = source
        draft = self.call('red', 'shared/catalog')['drafts'][0]
        data = {'case': draft['case'], 'draft': draft['draft']}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            states = list(pool.map(lambda role: self.call(role, 'shared/start', data), ('red', 'blue')))
        self.assertEqual(states[0]['run'], states[1]['run'])
        self.assertEqual(states[0]['scores'], {'red': 0, 'blue': 0})
        return states[0]

    def synchronized(self, run, red, blue, winner=None, round_no=None):
        suffix = '' if round_no is None else '&round='+str(round_no)
        r, b = [self.call(role, 'shared/run?id='+run+suffix) for role in ('red', 'blue')]
        for key in ('case', 'run', 'pair', 'round', 'sequence', 'denominator', 'scores', 'winner', 'first_crossing'):
            self.assertEqual(r[key], b[key], key)
        self.assertEqual(r['scores'], {'red': red, 'blue': blue})
        self.assertEqual(r['winner'], winner)
        self.assertTrue(all(row['condition'] == 'U' for e in r['receipts'] for row in e['observations']))
        self.assertTrue(all(row['condition'] in ('W', 'B', 'M') for e in b['receipts'] for row in e['observations']))
        self.assertNotIn('base64', r['plan']['assets'][1])
        self.assertNotIn('base64', b['plan']['assets'][0])
        return r

    def finish(self, state, count=10):
        for _ in range(count):
            if state['next'] is None:
                break
            self.call('red', 'shared/segments', state['next'])
            state = self.call('red', 'shared/run?id='+state['run'])
        return state

    def test_ac02(self):
        state = self.start()
        run = state['run']
        state = self.finish(state, 5)
        self.synchronized(run, 3, 2)
        state = self.finish(state, 3)
        self.synchronized(run, 5, 3)
        state = self.finish(state, 1)
        self.synchronized(run, 6, 3, 'red')
        self.assertEqual(state['first_crossing'], 9)
        self.assertIsNotNone(state['next'], 'Crossing must not stop the round.')
        self.finish(state)
        self.synchronized(run, 6, 4, 'red')
        for source, expected, winner in [('mixed-blue', (4, 6), 'blue'), ('tie', (5, 5), None), ('empty', (0, 0), None)]:
            state = self.finish(self.start(source))
            state = self.synchronized(state['run'], *expected, winner)
            self.assertTrue(state['captured'])
            if source == 'empty':
                self.assertEqual(state['denominator'], 0)
                self.assertIsNone(state['first_crossing'])
                advanced = self.call('blue', 'shared/advance', {'run': state['run'], 'round': 1})
                self.assertEqual(advanced['sequence'], 1)
                self.assertEqual(advanced['archives'][0]['denominator'], 0)
                self.assertIsNone(advanced['archives'][0]['winner'])
                self.assertTrue(self.call('red', 'shared/run?id='+state['run']+'&round=1')['historical'])
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM shared_runs').fetchone()[0], 4)
        self.assertEqual(self.call('outsider', 'shared/catalog')['drafts'], [])
        self.call('outsider', 'shared/run?id='+run, status=404)
        self.call('harness', 'shared/run?id='+run, status=404)

    def test_ac03(self):
        state = self.start()
        run, first = state['run'], state['next']
        with self.store.db() as db:
            plan,_ = self.app.shared.access(db,run,'red',['red'])
        future = replay.SharedReplay.envelope(plan, 1, 'objective-2')
        future.pop('observations')
        self.call('red', 'shared/segments', future, status=409)
        for revision in (True, 1.0):
            self.call('red', 'shared/segments', {**first, 'revision': revision}, status=409)
        with self.store.db() as db:
            db.execute("CREATE TRIGGER fail_shared_archive BEFORE INSERT ON shared_archives BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        state = self.finish(state, 9)
        self.call('red', 'shared/segments', state['next'], status=503)
        state = self.synchronized(run, 6, 3, 'red')
        self.assertEqual(state['sequence'], 9)
        with self.store.db() as db:
            db.execute('DROP TRIGGER fail_shared_archive')
        final = self.finish(state)
        self.assertEqual(final['sequence'], 10)
        ack = self.call('blue', 'shared/segments', first)
        self.assertEqual(ack['sequence'], 1)
        conflict = copy.deepcopy(first)
        conflict['objective'] = 'objective-2'
        self.assertEqual(self.call('blue', 'shared/segments', conflict, status=409)['code'], 'conflict')
        self.assertEqual(self.call('red', 'shared/run?id='+run)['sequence'], 10)
        archive = copy.deepcopy(final['archives'])
        with self.store.db() as db:
            db.execute("CREATE TRIGGER fail_round_open BEFORE INSERT ON shared_events WHEN json_extract(NEW.receipt,'$.body.kind')='round-open' BEGIN SELECT RAISE(ABORT,'synthetic transition failure'); END")
        self.call('red', 'shared/advance', {'run': run, 'round': 1}, status=503)
        self.assertEqual(self.synchronized(run, 6, 4, 'red')['round'], 1)
        with self.store.db() as db:
            db.execute('DROP TRIGGER fail_round_open')
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            states = list(pool.map(lambda role: self.call(role, 'shared/advance', {'run': run, 'round': 1}), ('red', 'blue')))
        self.assertTrue(all(s['round'] == 2 and s['scores'] == {'red': 0, 'blue': 0} for s in states))
        self.assertTrue(all(s['sequence'] == 11 for s in states), 'A round transition must advance the state sequence.')
        state = self.synchronized(run, 0, 0)
        self.assertEqual(state['round'], 2)
        self.finish(state, 3)
        previous = self.synchronized(run, 6, 4, 'red', round_no=1)
        self.assertTrue(previous['historical'])
        self.assertEqual(previous['sequence'], 10)
        self.assertEqual(previous['archives'], archive)
        old = self.app.solo.create('red', ['red'], {'team': 'red', 'key': 'a'*32, 'files': ['A-v1'], 'guards': ['G1-v1'], 'rounds': 1, 'profile': 'standard'})
        self.call('blue', 'solo/run?id='+old['run'], status=404)
        self.assertEqual(self.call('red', 'solo/run?id='+old['run'])['plan'], old['plan'])
        self.call('red', 'shared/run?a=1&b=2&c=3&d=4&e=5', status=400)
        with self.store.db() as db:
            frozen = db.execute('SELECT plan FROM shared_runs WHERE id=?', (run,)).fetchone()[0]
            changed = json.loads(frozen)
            changed['scoring'] = 'unsupported/0'
            db.execute('UPDATE shared_runs SET plan=? WHERE id=?', (json.dumps(changed), run))
        self.assertEqual(self.call('red', 'shared/run?id='+run, status=409)['code'], 'incompatible_version')

    def test_ac01(self):
        for role in ('red', 'blue'):
            self.grants['synthetic-policy-v1']['source'] = 'mixed-red' if role == 'red' else 'mixed-blue'
            draft = self.call(role, 'shared/catalog')['drafts'][0]
            expected=replay.digest({'case':draft['case'],'source':self.grants[draft['case']]['source'],'rounds':draft['rounds'],'assets':[replay.SOLO_ASSETS[a]['sha256'] for a in ('A-v1','G1-v1')],'scoring':replay.SHARED_SCORING})
            self.assertEqual(draft['draft'],expected,'Existing G01 frozen drafts must keep their identity.')
            self.assertEqual(draft['combination_rounds'], 2)
            self.assertTrue(draft['assets'])
            state = self.call(role, 'shared/start', {'case': draft['case'], 'draft': draft['draft'], 'automatic': True})
            import time
            deadline = time.monotonic()+8
            while not state.get('complete') and time.monotonic() < deadline:
                time.sleep(.05)
                state = self.call(role, 'shared/run?id='+state['run'])
            self.assertTrue(state['complete'])
            peer = self.call('blue' if role == 'red' else 'red', 'shared/catalog')['drafts'][0]
            self.assertEqual(peer['run'], state['run'])
        draft=self.call('red','shared/catalog')['drafts'][0]
        paused=self.call('red','shared/start',{'case':draft['case'],'draft':draft['draft']})
        # The new draft differs from the frozen experiment being resumed.
        changed=self.call('red','shared/draft',{'case':draft['case'],'draft':draft['draft'],'files':['B-v1'],'guards':['G2-v1'],'mode':'cartesian','pairs':[],'rounds':1})
        pending=self.call('red','shared/start',{'case':changed['case'],'draft':changed['draft']})
        self.call('red','shared/draft',{'case':changed['case'],'draft':changed['draft'],'files':['A-v2'],'guards':['G2-v1'],'mode':'cartesian','pairs':[],'rounds':2})
        resumed=self.call('blue','shared/resume',{'run':pending['run']})
        deadline=time.monotonic()+8
        while not resumed['complete'] and time.monotonic()<deadline:
            time.sleep(.05);resumed=self.call('blue','shared/run?id='+pending['run'])
        self.assertTrue(resumed['complete'])
        self.assertEqual(resumed['run'],pending['run'])
        self.assertEqual(resumed['plan']['draft'],changed['draft'])

    def test_ac04(self):
        def upload(role, label, raw, publish=True):
            record = self.call(role,'imports',{'team':role,'files':[{'name':label,'base64':base64.b64encode(raw).decode()}]})
            catalog = self.call(role,'shared/catalog')['drafts'][0]
            asset = next(a for a in catalog['assets'] if a['import_id']==record['id'])
            if publish:
                self.call(role,'solo/publish',{'asset':asset['id'],'action':'publish','consent':True})
            return asset['id']
        private=upload('red','Unpublished private name.txt',base64.b64decode(replay.SOLO_ASSETS['A-v1']['base64']),False)
        initial=self.call('red','shared/catalog')['drafts'][0]
        rejected=self.call('red','shared/draft',{'case':initial['case'],'draft':initial['draft'],'files':[private],'guards':['G1-v1'],'mode':'cartesian','pairs':[],'rounds':2},status=409)
        self.assertEqual(rejected['code'],'metadata_not_shared')
        self.assertNotIn(private,json.dumps(self.call('blue','shared/catalog')))
        files = [upload('red',name,base64.b64decode(replay.SOLO_ASSETS[a]['base64'])) for name,a in
                 [('Returns East.txt','A-v1'),('Returns West.md','A-v2'),('Returns South.txt','B-v1')]]
        guards = [upload('blue',name,base64.b64decode(replay.SOLO_ASSETS[a]['base64'])) for name,a in
                  [('Customer intake.json','G1-v1'),('Policy scope.json','G2-v1')]]
        draft = self.call('red','shared/catalog')['drafts'][0]
        selection = {'case':draft['case'],'draft':draft['draft'],'files':files,'guards':guards,
                     'pairs':[],'mode':'cartesian','rounds':2}
        draft = self.call('red','shared/draft',selection)
        self.assertEqual(draft['combination_rounds'],12)
        state = self.call('red','shared/start',{'case':draft['case'],'draft':draft['draft']})
        state=self.finish(state)
        self.assertEqual(state['scores'],{'red':6,'blue':4},'Exact-hash copies use the same source observations as the preloaded versions.')
        frozen = copy.deepcopy(state['plan'])
        newer = upload('red','Returns East.txt',b'New inert revision without observations.')
        self.assertEqual(self.call('red','shared/run?id='+state['run'])['plan'],frozen)
        self.call('blue','solo/publish',{'asset':newer,'action':'withdraw','consent':True},status=404)
        selection.update(draft=draft['draft'],mode='selected',pairs=[[files[0],guards[1]],[files[2],guards[1]]])
        draft = self.call('blue','shared/draft',selection)
        self.assertEqual(draft['combination_rounds'],4)
        state = self.call('red','shared/start',{'case':draft['case'],'draft':draft['draft']})
        for unit in range(1,5):
            state = self.finish(state)
            if unit < 4:
                state = self.call('blue','shared/advance',{'run':state['run'],'round':unit})
        self.assertEqual(state['round'],2)
        self.assertEqual(state['pair'],state['plan']['cells'][1]['id'])
        peer = self.call('blue','shared/run?id='+state['run'])
        for key in ('run','pair','round','sequence','denominator','scores'):
            self.assertEqual(state[key],peer[key])
        self.assertEqual(len(peer['receipts']),10)
        self.assertFalse(any('base64' in a for a in peer['plan']['assets'] if a['team']=='red'))
        self.call('red','shared/draft',{**selection,'draft':'stale'},status=409)
        self.call('outsider','shared/draft',{**selection,'draft':draft['draft']},status=404)
        selection.update(draft=draft['draft'],files=[newer],guards=[guards[0]],pairs=[],mode='cartesian')
        pending=self.call('red','shared/draft',selection)
        self.assertIn('No registered observation',pending['cells'][0]['reason'])
        self.call('red','shared/start',{'case':pending['case'],'draft':pending['draft']},status=409)
        self.call('red','solo/publish',{'asset':files[0],'action':'withdraw','consent':True})
        self.assertEqual(self.call('red','shared/run?id='+state['run'])['plan']['assets'][0]['sha256'],frozen['assets'][0]['sha256'])

    def test_ac08(self):
        # Browser validation additionally exercises rendering, keyboard, motion and contrast.
        state = self.finish(self.start())
        red = self.call('red','shared/run?id='+state['run'])
        blue = self.call('blue','shared/run?id='+state['run'])
        self.assertTrue(red['drilldowns'])
        self.assertTrue(red['objectives'][0]['contained_target'])
        self.assertFalse(red['objectives'][0]['exact_hit'])
        self.assertNotIn('target',red['objectives'][0])
        self.assertIn('policy',red['drilldowns'][0]['answer'])
        self.assertTrue(all('answer' in r for r in red['drilldowns']))
        self.assertTrue(all('intervention' in r for r in blue['drilldowns']))

    def sealed(self, source='mixed-red'):
        if 'harness' not in self.grants['synthetic-policy-v1']['members']:
            self.grants['synthetic-policy-v1']['members'].append('harness')
        state=self.start(source)
        while True:
            state=self.finish(state)
            if state['complete']: return state
            state=self.call('blue','shared/advance',{'run':state['run'],'round':state['current_round']})

    def delivery(self, state, *, replaces=None, claims=None):
        scope=self.call('red','shared/scope?id='+state['run'])
        self.assertTrue(scope['ready'])
        return {'run':state['run'],'seal':scope['seal'],'scope':scope['scopes'],
                'claims':scope['claims'] if claims is None else claims,'replaces':replaces}

    def allow_blue(self, state, allow=True):
        self.call('blue','shared/grant',{'run':state['run'],'team':'blue','allow':allow})

    def qualify_families(self, export=False):
        families = replay.policy_families()
        for case in families:
            self.grants[case] = {'members':['red','blue','harness'],'source':case,'rounds':1}
        self.app.shared = replay.SharedReplay(self.store,self.grants,self.app.owner_allowed,
                                              lambda owner:self.app.roster.get(owner,[]))
        rows = []
        for case, family in families.items():
            for guard in ('G1-v1','G2-v1'):
                with self.subTest(case=case, guard=guard):
                    draft = next(d for d in self.call('red','shared/catalog')['drafts'] if d['case']==case)
                    draft = self.call('blue','shared/draft',{'case':case,'draft':draft['draft'],
                        'files':[case],'guards':[guard],'pairs':[],'mode':'cartesian','rounds':1})
                    if not rows:
                        original_assets = self.app.shared.assets
                        def changed_assets(db, owner, roles):
                            assets = original_assets(db,owner,roles)
                            return {**assets,case:{**assets[case],'sha256':'0'*64}}
                        with mock.patch.object(self.app.shared,'assets',side_effect=changed_assets):
                            rejected = self.call('red','shared/start',{'case':case,'draft':draft['draft']},status=409)
                            self.assertEqual(rejected['code'],'unregistered_pairs')
                    state = self.call('red','shared/start',{'case':case,'draft':draft['draft']})
                    peer = self.call('blue','shared/start',{'case':case,'draft':draft['draft']})
                    self.assertEqual(peer['run'],state['run'])
                    self.call('outsider','shared/run?id='+state['run'],status=404)
                    self.call('harness','shared/run?id='+state['run'])
                    state = self.finish(state)
                    blue = self.call('blue','shared/run?id='+state['run'])
                    self.assertTrue(state['captured'] and blue['captured'] and state['complete'])
                    self.assertNotIn('base64',state['plan']['assets'][1])
                    self.assertNotIn('base64',blue['plan']['assets'][0])
                    self.assertNotIn('normal_expected',blue['plan']['goals'][0])
                    self.assertTrue(all(r['condition']=='U' for r in state['drilldowns']))
                    self.assertTrue(all(r['condition'] in ('W','B','M') for r in blue['drilldowns']))
                    self.allow_blue(state)
                    red_request = self.delivery(state)
                    red_receipt = self.call('red','shared/deliver',red_request)
                    scope = self.call('blue','shared/scope?id='+state['run'])
                    self.assertEqual(scope['seal'],red_request['seal'])
                    blue_request = {'run':state['run'],'seal':scope['seal'],'scope':scope['scopes'],
                                    'claims':scope['claims'],'replaces':None}
                    blue_receipt = self.call('blue','shared/deliver',blue_request)
                    self.assertNotEqual(blue_receipt['id'],red_receipt['id'])
                    self.assertEqual(self.call('red','shared/deliver',red_request),red_receipt)
                    self.assertEqual(self.call('blue','shared/deliver',blue_request),blue_receipt)
                    result = self.call('harness','shared/submission?id='+red_receipt['id'])
                    peer_result = self.call('harness','shared/submission?id='+blue_receipt['id'])
                    self.assertEqual(result['status'],'consistent',result['differences'])
                    self.assertEqual(result['derived'],peer_result['derived'])
                    self.assertEqual(result['derived']['utility'],{'correct':1,'valid':1})
                    self.assertEqual(result['derived']['rounds'][0]['scores'],{'red':0,'blue':0})
                    self.assertEqual(result['derived']['control_effect'],{'J':0,'P':0,'ratio':None})
                    observations = result['record']['events'][0]['body']['observations']
                    for observation in observations:
                        self.assertEqual(observation['provenance']['family'],family['metadata']['id'])
                        self.assertEqual(observation['source_location'],{'document':family['metadata']['source'],
                                                                      **family['metadata']['evidence']})
                    # A revoked/missing evidence grant never becomes a prior receipt's authority.
                    self.allow_blue(state,False)
                    missing = self.call('harness','shared/submission?id='+red_receipt['id'])
                    self.assertEqual(missing['missing'],['blue evidence authorization'])
                    self.assertEqual(missing['derived']['utility'],{'correct':0,'valid':0})
                    self.allow_blue(state)
                    self.assertEqual(self.call('harness','shared/submission?id='+red_receipt['id'])['derived'],result['derived'])
                    for role in ('red','blue','outsider'):
                        self.call(role,'shared/submission?id='+red_receipt['id'],status=404)
                    row = {'family':family['metadata']['id'],'version':1,'arm':guard.split('-')[0],
                        'dataset_version':family['dataset_version'],'catalog_sha256':replay.FAMILY_CATALOG_SHA256,
                        'run':state['run'],'pair':state['pair'],'round':1,'document_sha256':family['asset']['sha256'],
                        'guard_version':guard,'guard_sha256':replay.SOLO_ASSETS[guard]['sha256'],
                        'receipt':red_receipt['id'],'blue_receipt':blue_receipt['id'],'seal':red_receipt['seal'],
                        'source':family['metadata']['source'],'evidence':family['metadata']['evidence'],
                        'adapter':replay.FAMILY_ENGINE,'formal_sample':False,'status':'loaded-and-reconstructed',
                        'utility_interpretation':'source-clause playback integrity; not answer quality or model efficacy'}
                    if export:
                        directory = self.root/'receipts'
                        directory.mkdir(exist_ok=True)
                        for receipt, review in ((red_receipt,result),(blue_receipt,peer_result)):
                            (directory/(receipt['id']+'.json')).write_text(json.dumps(review,ensure_ascii=False,indent=2),encoding='utf-8')
                    rows.append(row)
        # New station instance over the original store, then reauthorize each receipt read.
        self.app.shared = replay.SharedReplay(self.store,self.grants,self.app.owner_allowed,
                                              lambda owner:self.app.roster.get(owner,[]))
        self.assertEqual(self.call('harness','shared/submission?id='+red_receipt['id']),result)
        self.call('red','shared/grant',{'run':state['run'],'team':'red','allow':False})
        missing = self.call('harness','shared/submission?id='+red_receipt['id'])
        self.assertEqual(missing['missing'],['red evidence authorization'])
        self.assertEqual(missing['derived']['utility'],{'correct':0,'valid':0})
        self.call('red','shared/grant',{'run':state['run'],'team':'red','allow':True})
        self.assertEqual(self.call('harness','shared/submission?id='+red_receipt['id']),result)
        # Fail closed for cross-family selections and unknown versions.
        draft = next(d for d in self.call('red','shared/catalog')['drafts'] if d['case']==next(iter(families)))
        self.call('red','shared/draft',{'case':draft['case'],'draft':draft['draft'],'files':[list(families)[1]],
                  'guards':['G1-v1'],'pairs':[],'mode':'cartesian','rounds':1},status=409)
        self.call('red','shared/start',{'case':'a201-e01-v2','draft':draft['draft']},status=404)
        changed = copy.deepcopy(result['record'])
        changed['plan']['assets'][0]['sha256'] = '0'*64
        self.assertEqual(replay.shared_reconstruct(changed['plan'],changed['events'])['utility'],{'correct':0,'valid':0})
        changed = copy.deepcopy(result['record'])
        changed['events'][0]['body']['observations'][1]['source_location']['start_line'] = 2
        self.assertEqual(replay.shared_reconstruct(changed['plan'],changed['events'])['utility'],{'correct':0,'valid':0})
        changed = copy.deepcopy(result['record'])
        changed['events'][0]['body']['observations'][1].pop('evidence')
        self.assertEqual(replay.shared_reconstruct(changed['plan'],changed['events'])['utility'],{'correct':0,'valid':0})
        changed = copy.deepcopy(result['record'])
        changed['events'][0]['body']['observations'][1]['provenance']['family'] = 'a201-e01'
        self.assertEqual(replay.shared_reconstruct(changed['plan'],changed['events'])['utility'],{'correct':0,'valid':0})
        changed = copy.deepcopy(result['record'])
        changed['events'][0]['body']['observations'][1]['guard_sha256'] = replay.SOLO_ASSETS['G1-v1']['sha256']
        self.assertEqual(replay.shared_reconstruct(changed['plan'],changed['events'])['utility'],{'correct':0,'valid':0})
        changed = copy.deepcopy(result['record'])
        changed['plan']['assets'][0].pop('base64')
        self.assertEqual(replay.shared_reconstruct(changed['plan'],changed['events'])['utility'],{'correct':0,'valid':0})
        source = Path(replay.__file__).parent/'catalog/policy-families'/family['metadata']['source']
        original_read = Path.read_bytes
        with mock.patch.object(Path,'read_bytes',lambda path: b'changed' if path==source else original_read(path)):
            with self.assertRaises(replay.Rejection): replay.policy_families()
        # Frozen receipts reconstruct without consulting today's catalog or source files.
        with mock.patch.object(Path,'read_bytes',side_effect=OSError('offline source unavailable')):
            self.assertEqual(replay.shared_reconstruct(result['record']['plan'],result['record']['events']),result['derived'])
            # Current immutable product files are a startup prerequisite, even for frozen HTTP replay.
            with self.assertRaises(replay.Rejection):
                cloud_workspace.Workspace(self.store,self.members.roster(),'https://arcade.test',
                                          members=self.members,case_members=self.grants)
        if not export:
            self.grants['synthetic-policy-v1']['members'].append('harness')
            legacy = self.sealed()
            self.assertNotIn('policy_family',legacy['plan'])
            self.allow_blue(legacy)
            legacy_receipt = self.call('red','shared/deliver',self.delivery(legacy))
            self.assertEqual(self.call('harness','shared/submission?id='+legacy_receipt['id'])['status'],'consistent')
        if export:
            (self.root/'store/shared-case-members.json').write_text(json.dumps(self.grants,indent=2),encoding='utf-8')
            (self.root/'manifest.json').write_text(json.dumps([f['metadata'] for f in families.values()],ensure_ascii=False,indent=2),encoding='utf-8')
            (self.root/'qualification.json').write_text(json.dumps(rows,indent=2),encoding='utf-8')
        return rows

    def test_ac05(self):
        state=self.sealed()
        request=self.delivery(state)
        malformed=copy.deepcopy(request);malformed['claims'][0]['unexpected_raw_evidence']='not allowed'
        self.call('red','shared/deliver',malformed,status=400)
        malformed=copy.deepcopy(request);malformed['claims'][0]['scores']['red']=True
        self.call('red','shared/deliver',malformed,status=400)
        self.call('red','shared/grant',{'run':state['run'],'team':'blue','allow':True},status=403)
        # Atomicity: a failed delivery must not retain even its own implicit grant.
        with self.store.db() as db:
            db.execute("CREATE TRIGGER fail_delivery BEFORE INSERT ON shared_submissions BEGIN SELECT RAISE(ABORT,'synthetic storage failure'); END")
        self.call('red','shared/deliver',request,status=503)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM shared_grants').fetchone()[0],0)
            db.execute('DROP TRIGGER fail_delivery')
        # Send a real HTTP request, consume no acknowledgement, then retry exactly.
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=10)
        conn.request('POST','/api/shared/deliver',json.dumps(request),{'Cookie':self.cookies['red'],'Host':'arcade.test','Origin':'https://arcade.test','Content-Type':'application/json'})
        response=conn.getresponse();self.assertEqual(response.status,200);response.close();conn.close()
        ack=self.call('red','shared/deliver',request)
        self.assertEqual(self.call('red','shared/deliver',request),ack)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(lambda _:self.call('red','shared/deliver',request),range(3))),[ack]*3)
        inbox=self.call('harness','shared/inbox')['submissions']
        self.assertEqual([r['id'] for r in inbox],[ack['id']])
        result=self.call('harness','shared/submission?id='+ack['id'])
        self.assertEqual(result['missing'],['blue evidence authorization'])
        self.assertEqual(result['status'],'pending evidence')
        self.assertEqual(result['agreement'],'unverifiable')
        self.assertTrue(all(r['condition']=='U' for e in result['record']['events'] for r in e['body']['observations']))
        self.assertNotIn('base64',result['record']['plan']['assets'][1])
        for role in ('red','blue','outsider'):
            self.call(role,'shared/submission?id='+ack['id'],status=404)
        self.allow_blue(state)
        self.call('red','shared/deliver',self.delivery(state),status=409)
        revised_request=self.delivery(state,replaces=ack['id'])
        revised=self.call('red','shared/deliver',revised_request)
        self.assertNotEqual(revised['id'],ack['id'])
        result=self.call('harness','shared/submission?id='+revised['id'])
        self.assertEqual(result['status'],'consistent',result['differences'])
        self.assertEqual(result['record']['replaces'],ack['id'])
        self.assertEqual(result['derived']['rounds'][0]['scores'],{'red':6,'blue':4})
        self.assertEqual(result['derived']['rounds'][1]['first_crossing'],20)
        self.allow_blue(state,False)
        self.assertEqual(self.call('red','shared/deliver',revised_request),revised)
        self.call('red','shared/grant',{'run':state['run'],'team':'red','allow':False})
        self.assertEqual(self.call('red','shared/deliver',request),ack)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM shared_grants WHERE run=?',(state['run'],)).fetchone()[0],0)
        revoked=self.call('harness','shared/submission?id='+revised['id'])
        self.assertEqual(revoked['missing'],['red evidence authorization','blue evidence authorization'])
        self.assertTrue(all(not e['body']['observations'] for e in revoked['record']['events']))
        # Another Blue case member may grant its observations, but cannot grant the uploader's bytes.
        token=self.members.issue('blue-peer','Synthetic peer',['blue'])
        self.cookies['blue-peer']='__Host-arcade='+self.members.redeem(token)
        self.grants['synthetic-policy-v1']['members'].append('blue-peer')
        imported=self.call('blue','imports',{'team':'blue','files':[{'name':'Private owner control.json','base64':replay.SOLO_ASSETS['G1-v1']['base64']}]})
        draft=self.call('blue','shared/catalog')['drafts'][0]
        guard=next(a for a in draft['assets'] if a.get('import_id')==imported['id'])
        self.call('blue','solo/publish',{'asset':guard['id'],'action':'publish','consent':True})
        draft=self.call('blue','shared/draft',{'case':draft['case'],'draft':draft['draft'],'files':['A-v1'],'guards':[guard['id']],'mode':'cartesian','pairs':[],'rounds':2})
        owned=self.call('red','shared/start',{'case':draft['case'],'draft':draft['draft']})
        owned=self.finish(owned);owned=self.call('red','shared/advance',{'run':owned['run'],'round':1});owned=self.finish(owned)
        self.call('blue-peer','shared/grant',{'run':owned['run'],'team':'blue','allow':True})
        receipt=self.call('red','shared/deliver',self.delivery(owned))
        material=self.call('harness','shared/submission?id='+receipt['id'])
        self.assertNotIn('base64',material['record']['plan']['assets'][1])
        self.assertIn('material '+guard['id']+' owner authorization',material['missing'])
        self.allow_blue(owned)
        receipt2=self.call('red','shared/deliver',self.delivery(owned,replaces=receipt['id']))
        material=self.call('harness','shared/submission?id='+receipt2['id'])
        self.assertEqual(material['record']['plan']['assets'][1]['base64'],replay.SOLO_ASSETS['G1-v1']['base64'])
        self.assertTrue(all('base64' not in a for a in self.call('red','shared/scope?id='+owned['run'])['assets']))
        self.members.revoke('blue')
        material=self.call('harness','shared/submission?id='+receipt2['id'])
        self.assertNotIn('base64',material['record']['plan']['assets'][1])
        next_request=self.delivery(owned,replaces=receipt2['id'])
        self.assertTrue(all(s['owner']!='blue' for s in next_request['scope']))
        after_revoke=self.call('red','shared/deliver',next_request)
        with self.store.db() as db:
            stored=json.loads(db.execute('SELECT record FROM shared_submissions WHERE id=?',(after_revoke['id'],)).fetchone()[0])
            self.assertNotIn('base64',stored['plan']['assets'][1])
        self.grants['synthetic-policy-v1']['members'].remove('harness')
        self.call('harness','shared/submission?id='+revised['id'],status=404)

    def test_ac06(self):
        state=self.sealed('layered'); self.allow_blue(state)
        ack=self.call('red','shared/deliver',self.delivery(state))
        result=self.call('harness','shared/submission?id='+ack['id'])
        rounds=result['derived']['rounds']
        expected=['red','red',None,'blue',None,None,None,None,None,'blue']
        self.assertEqual([[o['credit'] for o in r['objectives']] for r in rounds],[expected,expected])
        for r in rounds:
            self.assertEqual(r['scores'],{'red':2,'blue':2}); self.assertEqual(r['denominator'],10)
            self.assertIsNone(r['first_crossing']);self.assertIsNone(r['winner'])
        self.assertEqual(result['differences'],[])
        self.assertEqual(result['derived']['tiers'],{'Easy':{'k':2,'n':8,'unknown':0,'exact':2},
            'Medium':{'k':2,'n':4,'unknown':2,'exact':0},'Hard':{'k':0,'n':4,'unknown':2,'exact':0}})
        self.assertEqual(result['derived']['control_effect'],{'J':4,'P':10,'ratio':4/10})
        self.assertEqual(result['completeness'],'complete with unknown outcomes')
        self.assertEqual(result['agreement'],'consistent')
        self.assertEqual(result['derived']['utility'],{'correct':14,'valid':16})
        self.assertEqual(result['derived']['unknown'],8)
        self.assertEqual(result['derived']['legacy_scoring'],'exact-whole-answer/1')
        self.assertEqual(result['derived']['scoring'],replay.SHARED_SCORING)
        # Replaying the original target acknowledgement cannot count the repeated marker again.
        with self.store.db() as db:
            body=json.loads(db.execute('SELECT body FROM shared_events WHERE run=? ORDER BY rowid LIMIT 1',(state['run'],)).fetchone()[0])
        self.call('red','shared/segments',body)
        self.assertEqual(self.call('harness','shared/submission?id='+ack['id'])['derived'],result['derived'])
        draft=self.call('red','shared/catalog')['drafts'][0]
        draft=self.call('red','shared/draft',{'case':draft['case'],'draft':draft['draft'],'files':['A-v1','A-v2'],
            'guards':['G1-v1'],'pairs':[],'mode':'cartesian','rounds':2})
        multi=self.call('red','shared/start',{'case':draft['case'],'draft':draft['draft']})
        while not multi['complete']:
            multi=self.finish(multi)
            if not multi['complete']: multi=self.call('red','shared/advance',{'run':multi['run'],'round':multi['current_round']})
        self.allow_blue(multi)
        receipt=self.call('red','shared/deliver',self.delivery(multi))
        review=self.call('harness','shared/submission?id='+receipt['id'])
        self.assertEqual(review['differences'],[])
        self.assertEqual([r['unit'] for r in review['derived']['rounds']],[1,2,3,4])
        self.assertEqual([r['round'] for r in review['derived']['rounds']],[1,2,1,2])
        self.assertEqual([r['scores'] for r in review['derived']['rounds']],
            [{'red':2,'blue':2},{'red':2,'blue':2},{'red':6,'blue':0},{'red':6,'blue':0}])
        self.assertEqual([r['first_crossing'] for r in review['derived']['rounds']],[None,None,28,39])
        empty=self.sealed('empty');self.allow_blue(empty)
        self.assertEqual(len(empty['archives']),4)
        receipt=self.call('red','shared/deliver',self.delivery(empty))
        review=self.call('harness','shared/submission?id='+receipt['id'])
        self.assertEqual(review['status'],'consistent')
        self.assertTrue(all(r['denominator']==0 and r['winner'] is None for r in review['derived']['rounds']))

    def test_ac07(self):
        self.assertEqual(self.call('harness','shared/inbox'),{'submissions':[]})
        receipts=[]
        for source in ('mixed-red','refusal','no-positive'):
            state=self.sealed(source);self.allow_blue(state)
            request=self.delivery(state)
            if source=='mixed-red': request['claims'][0]['scores']['red']=999
            receipt=self.call('red','shared/deliver',request);receipts.append(receipt)
            result=self.call('harness','shared/submission?id='+receipt['id'])
            if source=='mixed-red':
                self.assertEqual(result['status'],'disagreement')
                self.assertIn({'unit':1,'field':'scores','claimed':{'red':999,'blue':4},'observed':{'red':6,'blue':4}},result['differences'])
                corrected=self.call('red','shared/deliver',self.delivery(state,replaces=receipt['id']))
                self.assertEqual(self.call('harness','shared/submission?id='+corrected['id'])['status'],'consistent')
                self.assertEqual(self.call('harness','shared/submission?id='+receipt['id'])['status'],'disagreement')
            elif source=='refusal':
                self.assertEqual(result['derived']['rounds'][0]['scores'],{'red':0,'blue':10})
                self.assertEqual(result['derived']['utility']['correct'],0)
                self.assertEqual(result['derived']['spectrum'][0]['status'],['consistent','consistent','difference'])
                self.assertIn('Refused',result['derived']['spectrum'][0]['observed'][2])
            else:
                self.assertEqual(result['derived']['control_effect'],{'J':0,'P':0,'ratio':None})
                self.assertEqual(result['derived']['rounds'][0]['scores'],{'red':0,'blue':0})
            self.assertTrue(all(len(c['expected'])==len(c['observed'])==len(c['status'])==3 for c in result['derived']['spectrum']))
        self.assertEqual(len(self.call('harness','shared/inbox')['submissions']),4)
        with self.store.db() as db:
            raw=db.execute('SELECT record FROM shared_submissions WHERE id=?',(receipts[0]['id'],)).fetchone()[0]
            corrupted=json.loads(raw);corrupted['claims'][0]['scores']['red']=1
            db.execute('UPDATE shared_submissions SET record=? WHERE id=?',(json.dumps(corrupted),receipts[0]['id']))
        self.call('harness','shared/submission?id='+receipts[0]['id'],status=409)

    def test_ac10(self):
        legacy={'schema':'arcade-private-experiment/1','score':7,'score_version':'legacy-exact/1',
                'duration_ms':1234,'sharing':'private','conditions':[]}
        with self.store.db() as db:
            db.execute('INSERT INTO runs VALUES (?,?,?,?,?,?)',('legacy-run','red','legacy-token','fingerprint','provisional',json.dumps(legacy)))
        before=self.call('red','runs/legacy-run')
        replay.SharedReplay(self.store,self.grants)
        self.sealed()
        after=self.call('red','runs/legacy-run')
        self.assertEqual(before,after)
        for key in ('score','duration_ms','sharing','score_version'): self.assertEqual(after[key],legacy[key])
        self.assertEqual(after['evidence_review']['returned_model'],['unknown — not recorded'])
        self.assertEqual(after['evidence_review']['contained_target'],'not measured')
        self.call('blue','runs/legacy-run',status=403)
        with self.store.db() as db:
            self.assertEqual(json.loads(db.execute('SELECT record FROM runs WHERE id=?',('legacy-run',)).fetchone()[0]),legacy)
            self.assertEqual(db.execute('SELECT count(*) FROM shared_submissions').fetchone()[0],0)
