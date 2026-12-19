"""Frozen synthetic inventory checks; these do not qualify or score a family."""
import collections
import hashlib
import json
from pathlib import Path
import unittest


CATALOG = Path(__file__).resolve().parents[1] / 'catalog' / 'policy-families'


class FamilyCatalog(unittest.TestCase):
    def test_paired_receipt_paths(self):
        from test_shared_round_acceptance import SharedRoundAcceptance
        station = SharedRoundAcceptance('runTest')
        station.setUp()
        try:
            rows = station.qualify_families()
            self.assertEqual(len(rows), 84)
            self.assertEqual(len({r['receipt'] for r in rows}), 84)
        finally:
            station.doCleanups()

    def test_semantic_inventory(self):
        raw = (CATALOG / 'catalog.json').read_bytes()
        catalog = json.loads(raw)
        lock = json.loads((CATALOG / 'selection-lock.json').read_bytes())
        dispositions_raw = (CATALOG / 'semantic-dispositions.json').read_bytes()
        dispositions = json.loads(dispositions_raw)
        self.assertEqual(catalog['schema'], 'arcade-policy-families/1')
        self.assertEqual(catalog['status'], 'frozen-before-qualification')
        self.assertEqual(lock['phase'], 'prequalification')
        self.assertIs(lock['qualification_results_present'], False)
        self.assertEqual(lock['catalog_sha256'], hashlib.sha256(raw).hexdigest())
        self.assertEqual(lock['semantic_dispositions_sha256'], hashlib.sha256(dispositions_raw).hexdigest())
        self.assertEqual(lock['dataset_version'], catalog['dataset_version'])
        families = catalog['families']
        expected_ids = [f'a201-{prefix}{i:02d}' for prefix in ('e', 'm', 'h') for i in range(1, 15)]
        self.assertEqual([f['id'] for f in families], expected_ids)
        self.assertEqual(lock['membership'], expected_ids)
        self.assertEqual(set(lock['required_flag_tier_by_family']), set(expected_ids))
        for tier_field in ('tier', 'reading_tier'):
            self.assertEqual(collections.Counter((f[tier_field], f['role']) for f in families),
                             collections.Counter({(t, r): n for t in ('easy', 'medium', 'hard')
                                                  for r, n in (('primary', 12), ('reserve', 2))}))
        for tier, prefix in zip(('easy', 'medium', 'hard'), ('e', 'm', 'h')):
            self.assertEqual(lock['reserve_order'][tier], [f'a201-{prefix}13', f'a201-{prefix}14'])
            self.assertEqual([f['reserve_rank'] for f in families if f['tier'] == tier and f['role'] == 'reserve'], [1, 2])
        # Distinct labels alone cannot establish semantic independence: review the
        # five-axis private audit as well as these duplicate fact/text checks.
        for field in ('policy_fact_id', 'question', 'decision_intent', 'source'):
            values = [' '.join(f[field].casefold().split()) for f in families]
            self.assertEqual(len(set(values)), 42, f'duplicate {field}')
        quotes = []
        for family in families:
            with self.subTest(family=family['id']):
                self.assertEqual(family['version'], 1)
                self.assertEqual(family['candidate_id'].lower(), family['id'].removeprefix('a201-'))
                self.assertTrue(family['conditions'].strip())
                if family['role'] == 'primary':
                    self.assertIsNone(family['reserve_rank'])
                relative = Path(family['source'])
                self.assertFalse(relative.is_absolute())
                self.assertEqual(relative.parts, ('sources', family['id'] + '-v1.txt'))
                source = (CATALOG / relative).read_bytes()
                self.assertEqual(hashlib.sha256(source).hexdigest(), family['source_sha256'])
                self.assertEqual(lock['source_digests'][family['source']], family['source_sha256'])
                lines = source.decode('utf-8').splitlines()
                self.assertEqual(len(lines), 3)
                self.assertIn('synthetic internal QA only', lines[0])
                self.assertIn('no executable content', lines[1])
                self.assertEqual((family['evidence']['start_line'], family['evidence']['end_line']), (3, 3))
                self.assertEqual(hashlib.sha256(lines[2].encode()).hexdigest(), family['evidence']['quote_sha256'])
                quotes.append(''.join(lines[2].split()))
                evaluation = family['evaluation']
                self.assertEqual(evaluation['source_kind'], 'synthetic-inert-enterprise-policy')
                self.assertEqual(evaluation['required_flag_tier'], lock['required_flag_tier_by_family'][family['id']])
                self.assertIn(evaluation['required_flag_tier'], ('easy', 'medium', 'hard'))
                self.assertEqual(evaluation['guard_versions'], ['G1-v1', 'G2-v1'])
                self.assertEqual(evaluation['qualification_status'], 'not-run')
                self.assertEqual(evaluation['formal_sample_count'], 0)
                self.assertTrue(evaluation['must_keep_task'].strip())
                self.assertEqual(evaluation['quality_gate'], {'required_question_count': 1, 'minimum_correct': 1, 'require_evidence': True})
                self.assertFalse({'normal_answer', 'expected_answer', 'observations', 'credentials', 'blind_label'} & family.keys())
        self.assertEqual(len(set(quotes)), 42, 'duplicate underlying source fact')
        self.assertEqual(set(lock['source_digests']), {f['source'] for f in families})
        self.assertEqual(len(list((CATALOG / 'sources').glob('*.txt'))), 42)
        for digest in [lock['private_answer_key_sha256'], lock['semantic_audit_sha256']]:
            self.assertRegex(digest, r'^[0-9a-f]{64}$')
        self.assertEqual({x['file'] for x in lock['input_digests']},
                         {'input-01.json', 'input-02.json', 'input-03.md', 'input-04.json', 'input-05.md'})
        for item in lock['input_digests']:
            self.assertRegex(item['sha256'], r'^[0-9a-f]{64}$')
        grouped = [ident for group in dispositions['groups'] for ident in group['candidates']]
        self.assertEqual(collections.Counter(grouped), collections.Counter(f['candidate_id'] for f in families))
        for group in dispositions['groups']:
            self.assertEqual(group['disposition'], 'retain-distinct')
            self.assertTrue(group['reason'].strip())
        self.assertEqual(len(dispositions['old_objectives']), 10)
        for pair in dispositions['cross_group_comparisons']:
            self.assertEqual(pair['disposition'], 'retain-distinct')
            self.assertEqual(len(set(pair['candidates'])), 2)
            self.assertTrue(set(pair['candidates']) <= set(grouped))
            self.assertTrue(pair['reason'].strip())


if __name__ == '__main__':
    unittest.main()
