import base64
import copy
import test_shared_round_acceptance as shared

class Acceptance(shared.unittest.TestCase):
    setUp = shared.SharedRoundAcceptance.setUp
    stop = shared.SharedRoundAcceptance.stop
    call = shared.SharedRoundAcceptance.call
    finish = shared.SharedRoundAcceptance.finish

    def test_version_intake(self):
        def upload(name, raw, key, status=200):
            return self.call('red', 'imports', {'team':'red', 'key':key, 'files':[{'name':name,'base64':base64.b64encode(raw).decode()}]}, status)
        first = upload('valid.md', b'Inert local test document.', 'material-retry-1')
        upload('invalid.json', b'{}', 'material-retry-2', 400)
        second = upload('other.txt', b'Another inert local test document.', 'material-retry-3')
        self.assertEqual(upload('valid.md', b'Inert local test document.', 'material-retry-1')['id'], first['id'])
        self.assertNotEqual(first['id'], second['id'])
        upload('changed.md', b'Changed material.', 'material-retry-1', 400)
        self.assertEqual(len(self.call('red','imports')), 2)
        assets = self.call('red','shared/catalog')['drafts'][0]['assets']
        own = next(a for a in assets if a.get('import_id') == first['id'])
        self.assertEqual(own['registered_with'], [])
        self.assertEqual(next(a for a in assets if a['id']=='A-v1')['registered_with'], ['G1-v1','G2-v1'])
        self.assertNotIn(own['id'], [a['id'] for a in self.call('blue','shared/catalog')['drafts'][0]['assets']])
        self.call('red','solo/publish',{'asset':own['id'],'action':'publish','consent':True})
        peer = next(a for a in self.call('blue','shared/catalog')['drafts'][0]['assets'] if a['id']==own['id'])
        self.assertNotIn('base64',peer)
        draft = self.call('red','shared/catalog')['drafts'][0]
        payload = {k:draft[k] for k in ('case','draft','files','guards','pairs','mode','rounds')}
        payload.update(files=['A-v1','A-v2'],guards=['G1-v1','G2-v1'],rounds=2)
        draft = self.call('red','shared/draft',payload)
        self.assertEqual(len(draft['cells']),4)
        self.assertEqual(draft['combination_rounds'],8)
        payload.update(draft=draft['draft'],rounds=1)
        pilot = self.call('red','shared/draft',payload)
        self.assertEqual(pilot['combination_rounds'],4)
        payload.update(draft=pilot['draft'],rounds=2)
        draft = self.call('red','shared/draft',payload)
        frozen = self.call('red','shared/start',{'case':draft['case'],'draft':draft['draft']})
        original = copy.deepcopy(frozen['plan'])
        payload.update(draft=draft['draft'],files=[own['id']])
        draft = self.call('red','shared/draft',payload)
        self.assertTrue(all(not c['measured'] and 'registered' in c['reason'] for c in draft['cells']))
        self.call('red','shared/start',{'case':draft['case'],'draft':draft['draft']},409)
        self.assertEqual(self.call('red','shared/run?id='+frozen['run'])['plan'],original)
        self.call('blue','imports',{'team':'red','files':[]},403)
