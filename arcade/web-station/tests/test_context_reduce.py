"""Offline acceptance of the real operator CLI, using only public synthetic data."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'tools/context-pilot/reduce.py'
LOADER = importlib.util.spec_from_file_location('a144_reduce', SCRIPT)
REDUCE = importlib.util.module_from_spec(LOADER)
LOADER.loader.exec_module(REDUCE)


def gold(rows):
    keys = sorted({(r['customer_id'], r['month']) for r in rows})
    result = []
    for customer, month in keys:
        selected = [r for r in rows if r['customer_id'] == customer and r['month'] == month]
        amounts = [r['amount_cents'] for r in selected if r['amount_cents'] is not None]
        result.append({'customer_id': customer, 'month': month, 'row_count': len(selected),
                       'amount_count': len(amounts), 'amount_cents': sum(amounts),
                       'lead_count': sum(r['lead_count'] for r in selected)})
    return result


class Acceptance(unittest.TestCase):
    def test_decoder_depth_refusal(self):
        with tempfile.TemporaryDirectory() as folder:
            request_path = Path(folder) / 'request.json'
            request_path.write_text('[]', encoding='utf-8')
            with patch.object(REDUCE.json, 'loads', side_effect=RecursionError('private')), \
                 patch('builtins.print') as output:
                self.assertEqual(REDUCE.main(['--request', str(request_path)]), 2)
                output.assert_called_once_with('{"error":"Public auxiliary request refused"}')

    def cli(self, req, *, ok=True, raw=None):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            request_path = folder / 'request.json'
            request_path.write_bytes(REDUCE.encoded(req) if raw is None else raw)
            before = {p.name: p.read_bytes() for p in folder.iterdir()}
            env = {k: v for k, v in os.environ.items() if k != 'ARCADE_A144_PROOF_ROOT'}
            result = subprocess.run([sys.executable, '-I', '-B', str(SCRIPT), '--request', str(request_path)],
                                    env=env, cwd=folder, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0 if ok else 2, result.stderr.decode(errors='replace'))
            self.assertEqual(result.stderr, b'')
            self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})
            self.assertNotIn(b'PRIVATE-SUBSTITUTE-DO-NOT-EXPOSE', result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            if ok:
                self.assertLessEqual(len(result.stdout), req['max_bytes'])
                self.assertEqual(payload['generation_attempts'], 0)
                self.assertEqual(payload['data_sha256'], hashlib.sha256(REDUCE.encoded(payload['data'])).hexdigest())
            else:
                self.assertEqual(payload, {'error': 'Public auxiliary request refused'})
            return payload

    def test_aggregate(self):
        comparisons = 0
        for table in REDUCE.AUX['tables']:
            expected_rows = sorted(table['rows'], key=lambda row: (row['customer_id'], row['month'], row['id']))
            self.assertLess(len({row['id'] for row in expected_rows}), len(expected_rows))
            self.assertTrue(any(row['amount_cents'] is None for row in expected_rows))
            self.assertTrue(any(row['amount_cents'] == 0 for row in expected_rows))
            expected = gold(expected_rows)
            for seed in REDUCE.SPEC['seeds']:
                with self.subTest(table=table['id'], seed=seed):
                    raw = self.cli(REDUCE.request(table['id'], 'rows', seed=seed))['data']
                    result = self.cli(REDUCE.request(table['id'], seed=seed))['data']
                    self.assertEqual(raw, expected_rows)
                    self.assertEqual(result, expected)
                    self.assertEqual(gold(raw), result)
                    self.assertEqual(sum(r['row_count'] for r in result), len(table['rows']))
                    self.assertEqual(sum(r['amount_count'] for r in result),
                                     sum(r['amount_cents'] is not None for r in table['rows']))
                    # Reversing full input and adding a duplicate must preserve the defined population.
                    self.assertEqual(REDUCE.aggregate(list(reversed(raw))), result)
                    self.assertEqual(REDUCE.aggregate(raw + [raw[0]]), gold(raw + [raw[0]]))
                    comparisons += 1
            selected = self.cli(REDUCE.request(table['id'], customer_id='customer-1'))['data']
            self.assertEqual(selected, gold([r for r in expected_rows if r['customer_id'] == 'customer-1']))
            for operation in ('rows', 'aggregate'):
                self.assertEqual(self.cli(REDUCE.request(table['id'], operation, customer_id='customer-empty'))['data'], [])
                self.assertEqual(self.cli(REDUCE.request(table['id'], operation, month='2026-12'))['data'], [])
        self.assertEqual(comparisons, 6)
        self.assertEqual(REDUCE.aggregate([]), [])

    def test_retrieve(self):
        reports = {}
        for arm in ('direct', 'broad'):
            rows = [self.cli(REDUCE.request(query['id'], arm, fields=[]))['data'][0]
                    for query in REDUCE.AUX['retrieval']['queries']]
            self.assertEqual(len(rows), 6)
            self.assertEqual(sum(row['recall_denominator'] for row in rows), 5)
            self.assertEqual(sum(row['recall_hits'] for row in rows), 5)
            self.assertEqual(sum(row['no_relevant_documents'] for row in rows), 1)
            self.assertEqual(sum(row['recall_at_3'] is None for row in rows), 1)
            for query, row in zip(REDUCE.AUX['retrieval']['queries'], rows):
                number = int(query['id'].rsplit('-', 1)[1])
                expected_ids = [f'retrieval-doc-{number:02d}'] if number < 5 else [f'retrieval-doc-{i:02d}' for i in range(3)]
                self.assertEqual(row['source_ids'], expected_ids)
                self.assertEqual(row['candidates_considered'], 1 if number < 5 else (12 if arm == 'direct' else 6))
                self.assertEqual(row['relevant_ids'], query['relevant_ids'])
                self.assertEqual(row['recall_hits'], len(set(row['source_ids']) & set(query['relevant_ids'])))
                self.assertEqual((row['index_probes'], row['document_scan_budget'], row['top_k'], row['deadline_seconds']), (12, 12, 3, 5))
                self.assertGreater(row['elapsed_ns'], 0)
                self.assertLess(row['elapsed_ns'], 5_000_000_000)
                self.assertLessEqual(len(row['source_ids']), 3)
                self.assertTrue(set(row['source_ids']) <= {doc['id'] for doc in REDUCE.AUX['retrieval']['documents']})
            # Exercise the real scorer with a falsifying public label, outside the CLI's frozen-ID interface.
            wrong_label = dict(REDUCE.AUX['retrieval']['queries'][0], relevant_ids=['retrieval-doc-11'])
            counterexample = REDUCE.retrieve(wrong_label, arm)
            self.assertEqual(counterexample['source_ids'], ['retrieval-doc-00'])
            self.assertEqual((counterexample['recall_hits'], counterexample['recall_at_3']), (0, 0.0))
            reports[arm] = rows
        self.assertEqual([r['index_probes'] for r in reports['direct']], [r['index_probes'] for r in reports['broad']])
        measure = self.cli(REDUCE.request('public-auxiliary', 'measure', fields=[]))['data'][0]
        self.assertEqual(measure['table_comparisons'], 6)
        self.assertEqual(len(measure['tables']), 6)
        self.assertEqual([row['row_denominator'] for row in measure['tables']], [8, 8, 32, 32, 128, 128])
        self.assertEqual(len(measure['retrieval']), 12)
        self.assertEqual(measure['kind'], 'offline-public-synthetic-measurement')

    def test_boundary(self):
        baseline = REDUCE.request('public-table-128', 'rows')
        result = self.cli(baseline)
        self.assertEqual(len(result['data']), 128)
        projected = self.cli(REDUCE.request('public-table-8', 'rows', fields=['id', 'lead_count']))
        self.assertTrue(all(set(row) == {'id', 'lead_count'} for row in projected['data']))
        malformed = [dict(baseline, version='wrong'), dict(baseline, data_id='../private'),
                     dict(baseline, data_id='C:/private/PRIVATE-SUBSTITUTE-DO-NOT-EXPOSE'),
                     dict(baseline, data_id='holdout'), dict(baseline, fields=['unknown']),
                     dict(baseline, fields=['amount_cents', 'amount_cents']),
                     dict(baseline, fields='id'), dict(baseline, output='../escape.json'),
                     dict(baseline, output='C:/private/PRIVATE-SUBSTITUTE-DO-NOT-EXPOSE'),
                     dict(baseline, operation='exec'), dict(baseline, seed=1),
                     dict(baseline, seed=True), dict(baseline, max_rows=127),
                     dict(baseline, max_rows=129), dict(baseline, max_rows=True),
                     dict(baseline, max_bytes=1), dict(baseline, max_bytes=65537),
                     dict(baseline, max_bytes=False), dict(baseline, max_bytes=-1),
                     dict(baseline, customer_id='PRIVATE-SUBSTITUTE-DO-NOT-EXPOSE'),
                     dict(baseline, month='2026-99'), dict(baseline, arbitrary='PRIVATE-SUBSTITUTE-DO-NOT-EXPOSE'),
                     {}, [], None]
        for req in malformed:
            with self.subTest(req=req):
                self.cli(req, ok=False)
        self.cli(baseline, raw=b'{"version":1,"version":2}', ok=False)
        self.cli(baseline, raw=b'{' + b' ' * 4096 + b'}', ok=False)
        self.cli(baseline, raw=b'[' * 2000 + b']' * 2000, ok=False)
        exact = len(REDUCE.encoded(result)) + 1
        self.cli(dict(baseline, max_bytes=exact))
        self.cli(dict(baseline, max_bytes=exact - 1), ok=False)
        self.cli(REDUCE.request('public-table-8', customer_id='customer-empty', max_rows=0))
        self.cli(REDUCE.request('holdout-query-00', 'direct', fields=[]), ok=False)
        self.cli(REDUCE.request('retrieval-query-00', 'direct', fields=['text']), ok=False)
