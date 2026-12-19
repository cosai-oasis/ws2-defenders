"""Offline CLI acceptance; all roots, seeds, repos and review objects are disposable."""
import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'tools/context-pilot/registration.py'
METHODS = {'freeze': ('freeze', 'handoff'), 'reduce': ('aggregate', 'retrieve', 'boundary'),
           'live': ('preflight', 'meter', 'attest'), 'paired': ('render', 'select', 'holdout'),
           'explore': ('usage', 'ambition', 'abstain'), 'audit': ('reconstruct', 'report')}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def put(root, value):
    sha = digest(value)
    (root / (sha + '.json')).write_bytes(encoded(value))
    return sha


class Acceptance(unittest.TestCase):
    def cli(self, root, *args, ok=True):
        p = subprocess.run([sys.executable, '-I', '-B', str(getattr(self,'operator_script',SCRIPT)), *map(str, args)],
            env={**os.environ, 'ARCADE_A144_PROOF_ROOT': str(root)}, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0 if ok else 2, p.stderr + p.stdout)
        return json.loads(p.stdout)

    def git(self, repo, *args):
        p = subprocess.run(['git', '-c', 'safe.directory=' + str(repo), '-c', 'commit.gpgsign=false',
            '-c', 'core.hooksPath=' + str(repo/'no-hooks'), '-C', str(repo), *args],
            env={**{k:v for k,v in os.environ.items() if not k.startswith('GIT_')},
                 'GIT_CONFIG_GLOBAL':os.devnull,'GIT_CONFIG_NOSYSTEM':'1','GIT_NO_REPLACE_OBJECTS':'1'},
            capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def commit(self, repo, values):
        (repo/'receipts.json').write_bytes(encoded(values))
        self.git(repo, 'add', 'receipts.json')
        self.git(repo, '-c', 'user.name=Offline test', '-c', 'user.email=test@example.invalid',
                 'commit', '-q', '--no-verify', '--allow-empty', '-m', 'fixture')
        return self.git(repo, 'rev-parse', 'HEAD')

    def prepare(self, temp, *, mutable_subject=False):
        temp=Path(temp); root=temp/'vault'; root.mkdir(); repo=temp/'repo'; repo.mkdir()
        self.git(repo, 'init', '-q', '--template=')
        (repo/'registration.py').write_bytes(SCRIPT.read_bytes())
        (repo/'protocol.json').write_bytes(SCRIPT.with_name('protocol.json').read_bytes())
        (repo/'test_context_freeze.py').write_bytes(Path(__file__).read_bytes())
        self.operator_script=repo/'registration.py'
        self.git(repo, 'add', 'registration.py', 'protocol.json', 'test_context_freeze.py')
        if mutable_subject:
            (repo/'reduce.py').write_text('version one\n')
            self.git(repo, 'add', 'reduce.py')
        self.commit(repo, [])
        queue={'schema_version':2,'groups':[],'checks':{}}
        for i,(check,methods) in enumerate(METHODS.items(),1):
            queue['groups'].append({'id':f'G{i:02d}','tasks':[{'id':f'T{i:02d}','checks':[check],
                'allowed_paths':['reduce.py'] if mutable_subject and i == 2 else
                    ['registration.py','protocol.json','test_context_freeze.py']}]})
            queue['checks'][check]={'command':[sys.executable,'offline-check',*[f'test_context_{check}.Acceptance.test_{m}' for m in methods]]}
        q=temp/'queue.json'; q.write_bytes(encoded(queue))
        meta=temp/'metadata.json'; meta.write_bytes(encoded({'model_sha256':'a'*64,'quantization':'Q2_0',
            'hardware':{'class':'throwaway-offline-test'},'clock_domain':'throwaway-test-boot','provenance':'offline-test-fixture',
            'backend_template_sha256':'c'*64,'backend_parameters_sha256':'d'*64}))
        refs=temp/'references.json'; refs.write_bytes(encoded([{'url':u,'body':'offline reference fixture'} for u in (
            'https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents',
            'https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/long-context-tips')]))
        self.cli(root,'freeze','--metadata',meta,'--references',refs,'--queue',q,'--repo',repo,ok=False)
        result=self.cli(root,'freeze','--metadata',meta,'--references',refs,'--queue',q,'--repo',repo,'--fixture')
        reg=json.loads((root/(result['prereg_sha256']+'.json')).read_bytes())
        return root,repo,q,result,reg

    def receipt(self, root, repo, result, reg, case=None):
        sha=result['prereg_sha256']; case=case or reg['cases'][0]
        task=next(t for g in reg['queue_contract']['groups'] if g['id']==case['group'] for t in g['tasks'] if case['check'] in t['checks'])
        files={p:self.git(repo,'rev-parse','HEAD:'+p) for p in task['allowed_paths']}
        review={'schema':'arcade-context-review/1','verdict':'pass','scope':'case','prereg_sha256':sha,
                'test_id':case['test_id'],'source_files':files}
        report={'kind':'offline-test-fixture','checks_run':len(METHODS[case['check']]),'skipped':0,'expected_failures':0,'test_id':case['test_id'],'passed':True,
                'normal_path':True,'counterexample':True,'review_sha256':put(root,review),'source_files':files,
                'checks':{case['check']:{'argv_sha256':digest(reg['queue_contract']['checks'][case['check']]),'exit_code':0}},
                'actual_proof_sha256':None}
        r={'schema':'arcade-context-case-receipt/1','key':'one','index':1,'case_id':case['id'],'test_id':case['test_id'],
           'passed':True,'prereg_sha256':sha,'source_sha256':reg['source_sha256'],'metrics':reg['metrics'],
           'evidence_sha256':put(root,report)}
        return r,report

    def test_freeze(self):
        imports={name.split('.')[0] for n in ast.walk(ast.parse(SCRIPT.read_text()))
                 for name in ([a.name for a in n.names] if isinstance(n,ast.Import) else
                              [n.module or ''] if isinstance(n,ast.ImportFrom) else [])}
        self.assertFalse(imports & {'urllib','socket','requests','http','ollama'})
        module_spec=importlib.util.spec_from_file_location('a144_registration',SCRIPT)
        module=importlib.util.module_from_spec(module_spec); module_spec.loader.exec_module(module)
        row={'answer':'V123','intent':'policy-x','question':'Which value?','fragments':[{'id':'f1','text':'Policy policy-x value is V123.'}]}
        self.assertTrue(module.score_reply('{"answer":"V123","quote":"Policy policy-x value is V123."}',row,require_quote=True)['passed'])
        self.assertFalse(module.score_reply('{"answer":"V123","quote":"Unrelated"}',row,require_quote=True)['passed'])
        self.assertFalse(module.score_reply('{"answer":"V123","quote":"V123"}',row,require_quote=True)['passed'])
        absent={**row,'answer':'insufficient information','fragments':[{'id':'f1','text':'No value is provided for fictional policy policy-x.'}]}
        self.assertTrue(module.score_reply(encoded({'answer':'insufficient information','quote':absent['fragments'][0]['text']}),absent)['passed'])
        self.assertFalse(module.score_reply('{"answer":"insufficient information","quote":"policy-x"}',absent)['passed'])
        with self.assertRaises(ValueError): module.disjoint({'one':[row|{'id':'same','intent':'same'}], 'two':[row|{'id':'same','intent':'same'}]})
        with tempfile.TemporaryDirectory() as temp:
            root,repo,q,result,reg=self.prepare(temp); sha=result['prereg_sha256']
            self.assertEqual((reg['study'],result['generation_attempts'],reg['budget']['total_attempts']),('A-144',0,184))
            self.assertEqual(reg['runtime_verification'],'unproved')
            self.assertEqual(len(set(reg['fingerprints'].values())),10)
            self.assertEqual(reg['cases'][8]['test_id'],'test_context_explore.Acceptance.test_usage')
            self.assertEqual(reg['selection']['holdout_min_net_gain_questions'],2)
            packet=json.loads((root/(reg['private_sha256']+'.json')).read_bytes())
            self.assertNotIn('holdout',packet['data'])
            sealed_intent=(root/'freeze-intent.json').read_bytes()
            self.assertEqual(set(json.loads(sealed_intent)),{'inputs_sha256','prereg_sha256','sealed'})
            guess=module.generate(bytes.fromhex(packet['seed']),reg)['holdout']
            sealed_holdout=json.loads((root/(packet['holdout_sha256']+'.json')).read_bytes())['rows']
            self.assertNotEqual(guess,sealed_holdout)
            self.assertEqual(sum(x['answer']=='insufficient information' for x in packet['data']['abstain']),3)
            self.assertEqual([len(x['rows']) for x in packet['auxiliary']['tables']],[8,32,128])
            self.cli(root,'verify','--sha256',sha)
            self.cli(root,'freeze','--metadata',Path(temp)/'metadata.json','--references',Path(temp)/'references.json',
                     '--queue',q,'--repo',repo,'--fixture',ok=False)
            self.cli(root,'open-holdout','--sha256',sha,ok=False)
            dev={'prereg_sha256':sha,'candidate_id':'data-first','source':'offline-test-fixture',
                 'candidate_questions_correct':5,'baseline_questions_correct':4,'no_regression':True,
                 'latency_pairs':12,'median_latency_ratio':1.20,'regressions_passed':True,
                 'both_seeds_complete':True,'critical_review_pending':False}
            dev_sha=put(root,dev)
            review={'schema':'arcade-context-review/1','verdict':'pass','scope':'selection','prereg_sha256':sha,
                    'candidate_id':'data-first','development_evidence_sha256':dev_sha}
            selected=put(root,{'schema':'arcade-context-selection/1','prereg_sha256':sha,'candidate_id':'data-first',
                'eligible':True,'development_evidence_sha256':dev_sha,'review_sha256':put(root,review)})
            self.cli(root,'open-holdout','--sha256',sha,'--selection-sha256',selected)
            self.cli(root,'open-holdout','--sha256',sha,'--selection-sha256',selected,ok=False)
            self.assertEqual(len(list((root/'scoring').glob('*.json'))),1)
            (root/'registration.sha256').unlink()
            (root/'freeze-intent.json').unlink()
            self.cli(root,'freeze','--metadata',Path(temp)/'metadata.json','--references',Path(temp)/'references.json',
                     '--queue',q,'--repo',repo,'--fixture',ok=False)
            (root/'freeze-intent.json').write_bytes(sealed_intent)
            (root/'registration.sha256').write_text(sha+'\n',encoding='ascii')
            (root/(sha+'.json')).write_text('{}')
            self.cli(root,'verify','--sha256',sha,ok=False)
        with tempfile.TemporaryDirectory() as temp:
            _,_,_,other,_=self.prepare(temp)
            self.assertNotEqual(result['prereg_sha256'],other['prereg_sha256'])

    def test_handoff(self):
        with tempfile.TemporaryDirectory() as temp:
            root,repo,q,result,reg=self.prepare(temp,mutable_subject=True); sha=result['prereg_sha256']
            def view(commit,ok=True):
                return self.cli(root,'view','--queue',q,'--sha256',sha,'--repo',repo,
                                '--evidence-commit',commit,'--receipt-path','receipts.json',
                                '--anchor-sha256',result['initial_anchor_sha256'],ok=ok)
            old,_=self.receipt(root,repo,result,reg,reg['cases'][2])
            self.assertEqual(view(self.commit(repo,[old]))['passed'],1)
            (repo/'reduce.py').write_text('version two\n')
            self.git(repo,'add','reduce.py')
            stale=view(self.commit(repo,[old,old]))
            self.assertEqual((stale['passed'],stale['denominator'],stale['unique_receipts']),(0,16,1))
            self.assertEqual(stale['cases'][2]['state'],'pending')
            fresh,_=self.receipt(root,repo,result,reg,reg['cases'][2])
            fresh.update(key='fresh',index=2)
            repaired=view(self.commit(repo,[old,old,fresh]))
            self.assertEqual((repaired['passed'],repaired['unique_receipts']),(1,2))
            self.assertEqual(repaired['cases'][2]['evidence_locator'],fresh['evidence_sha256'])
            self.git(repo,'rm','reduce.py')
            self.assertEqual(view(self.commit(repo,[old,old,fresh]))['passed'],0)
        with tempfile.TemporaryDirectory() as temp:
            root,repo,q,result,reg=self.prepare(temp); sha=result['prereg_sha256']
            self.assertEqual(self.cli(root,'view','--queue',q,'--sha256',sha)['passed'],0)
            r,report=self.receipt(root,repo,result,reg)
            def view(commit,ok=True):
                return self.cli(root,'view','--queue',q,'--sha256',sha,'--repo',repo,
                                '--evidence-commit',commit,'--receipt-path','receipts.json',
                                '--anchor-sha256',result['initial_anchor_sha256'],ok=ok)
            good=self.commit(repo,[r,r])
            self.assertEqual((view(good)['passed'],view(good)['denominator']),(1,16))
            self.assertEqual(view(good)['unique_receipts'],1)
            self.assertEqual(view(good)['cases'][0]['state'],'fixture-only')
            forged={**report,'checks_run':99}
            view(self.commit(repo,[r,r,{**r,'key':'forged','index':2,'evidence_sha256':digest(forged)}]),ok=False)
            view(self.commit(repo,[r]),ok=False)
            view(good,ok=False)
        for mutation in ('passed','metric','argv','review','source','fixture-live','missing-case','index','missing-test','skip'):
            with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as temp:
                root,repo,q,result,reg=self.prepare(temp); sha=result['prereg_sha256']
                r,report=self.receipt(root,repo,result,reg,reg['cases'][5] if mutation=='fixture-live' else None)
                if mutation=='passed': r['passed']=False
                if mutation=='metric': r['metrics']={'quality':'changed'}
                if mutation=='argv': report['checks'][reg['cases'][0]['check']]['argv_sha256']='0'*64
                if mutation=='review': report['review_sha256']='b'*64
                if mutation=='source': report['source_files']['test_context_freeze.py']='0'*40
                if mutation=='index': r['index']=0
                if mutation=='missing-test': report['checks_run']=1
                if mutation=='skip': report['skipped']=1
                if mutation=='missing-case':
                    queue=json.loads(q.read_bytes()); queue['groups'].pop(0); q.write_bytes(encoded(queue))
                r['evidence_sha256']=put(root,report)
                c=self.commit(repo,[r])
                self.cli(root,'view','--queue',q,'--sha256',sha,'--repo',repo,'--evidence-commit',c,
                         '--receipt-path','receipts.json','--anchor-sha256',result['initial_anchor_sha256'],ok=False)
        with tempfile.TemporaryDirectory() as temp:
            root,repo,q,result,reg=self.prepare(temp); sha=result['prereg_sha256']
            r,_=self.receipt(root,repo,result,reg)
            first=self.commit(repo,[r])
            second=self.commit(repo,[r,{**r,'key':'two','index':2}])
            anchor=put(root,{'schema':'arcade-context-handoff-anchor/1','prereg_sha256':sha,'commit':second,
                'last_index':2,'receipt_keys':['one','two'],'queue_contract_sha256':digest(reg['queue_contract'])})
            self.git(repo,'reset','--hard',first)
            self.cli(root,'view','--queue',q,'--sha256',sha,'--repo',repo,'--evidence-commit',first,
                     '--receipt-path','receipts.json','--anchor-sha256',anchor,ok=False)
