"""Non-generative operator for G01's registered public auxiliary data only.

Run with --request FILE; stdout is the only output destination. No campaign
vault, model endpoint, primary fragments or holdout is accessed by this module.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import random
import re
import sys
import time


MODULE = importlib.util.spec_from_file_location('a144_public_registrar', Path(__file__).with_name('registration.py'))
REGISTRAR = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(REGISTRAR)
SPEC = REGISTRAR.protocol()
AUX = REGISTRAR.auxiliary(SPEC)
FIELDS = tuple(SPEC['auxiliary_data']['table_fields'])
SUMMARY_FIELDS = ('customer_id', 'month', 'row_count', 'amount_count', 'amount_cents', 'lead_count')
REQUEST_FIELDS = {'version', 'data_id', 'operation', 'fields', 'customer_id', 'month', 'seed', 'output', 'max_rows', 'max_bytes'}


def require(ok):
    if not ok:
        raise ValueError('Public auxiliary request refused')


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')


def request(data_id='public-table-8', operation='aggregate', **changes):
    """Build the explicit operator contract; validation remains in execute()."""
    return {'version': AUX['version'], 'data_id': data_id, 'operation': operation,
            'fields': list(FIELDS if operation == 'rows' else SUMMARY_FIELDS),
            'customer_id': None, 'month': None, 'seed': SPEC['seeds'][0],
            'output': 'stdout', 'max_rows': 128, 'max_bytes': 65536, **changes}


def aggregate(rows):
    groups = {}
    for row in rows:
        key = (row['customer_id'], row['month'])
        item = groups.setdefault(key, dict(zip(SUMMARY_FIELDS, (*key, 0, 0, 0, 0))))
        item['row_count'] += 1
        item['lead_count'] += row['lead_count']
        if row['amount_cents'] is not None:
            item['amount_count'] += 1
            item['amount_cents'] += row['amount_cents']
    return [groups[key] for key in sorted(groups)]


def tokens(text):
    return frozenset(re.findall(r'[a-z0-9]+', text.casefold()))


INDEX = tuple((doc['id'], tokens(doc['text'])) for doc in AUX['retrieval']['documents'])


def retrieve(query, arm):
    started = time.perf_counter_ns()
    query_tokens = tokens(query['text'])
    scored = []
    scanned = 0
    for doc_id, terms in INDEX:
        require((time.perf_counter_ns() - started) / 1e9 < SPEC['auxiliary_data']['retrieval_deadline_seconds'])
        scanned += 1
        overlap = len(query_tokens & terms)
        if overlap:
            scored.append((overlap, doc_id, query_tokens <= terms))
    scored.sort(key=lambda row: (-row[0], row[1]))
    if arm == 'broad':
        # The frozen auxiliary corpus is small; candidates are index metadata.
        candidates = scored[:6]
        candidates.sort(key=lambda row: (-row[2], -row[0], row[1]))
    else:
        candidates = scored
    ids = [row[1] for row in candidates[:SPEC['auxiliary_data']['retrieval_top_k']]]
    relevant = set(query['relevant_ids'])
    hits = len(relevant & set(ids))
    elapsed = time.perf_counter_ns() - started
    require(elapsed / 1e9 < SPEC['auxiliary_data']['retrieval_deadline_seconds'])
    return {'query_id': query['id'], 'arm': arm, 'source_ids': ids,
            'relevant_ids': sorted(relevant), 'recall_hits': hits,
            'recall_denominator': len(relevant), 'recall_at_3': hits / len(relevant) if relevant else None,
            'no_relevant_documents': not relevant, 'index_probes': scanned, 'document_scan_budget': 12,
            'candidates_considered': len(candidates), 'top_k': 3, 'deadline_seconds': 5,
            'elapsed_ns': elapsed}


def execute(req):
    require(type(req) is dict and set(req) == REQUEST_FIELDS)
    require(req['version'] == AUX['version'] and req['output'] == 'stdout')
    require(type(req['seed']) is int and req['seed'] in SPEC['seeds'])
    require(type(req['max_rows']) is int and 0 <= req['max_rows'] <= 128)
    require(type(req['max_bytes']) is int and 0 < req['max_bytes'] <= 65536)
    require(type(req['fields']) is list and all(type(f) is str for f in req['fields']))
    require(len(req['fields']) == len(set(req['fields'])))
    require(req['operation'] in ('rows', 'aggregate', 'direct', 'broad', 'measure'))
    if req['operation'] in ('direct', 'broad'):
        require(req['fields'] == [] and req['customer_id'] is None and req['month'] is None)
        query = next((q for q in AUX['retrieval']['queries'] if q['id'] == req['data_id']), None)
        require(query is not None)
        data = [retrieve(query, req['operation'])]
    elif req['operation'] == 'measure':
        require(req['data_id'] == 'public-auxiliary' and req['fields'] == []
                and req['customer_id'] is None and req['month'] is None)
        data = [measure()]
    else:
        table = next((table for table in AUX['tables'] if table['id'] == req['data_id']), None)
        require(table is not None)
        require(req['customer_id'] in (None, 'customer-0', 'customer-1', 'customer-2', 'customer-empty'))
        require(req['month'] in (None, '2026-01', '2026-02', '2026-03', '2026-12'))
        allowed = FIELDS if req['operation'] == 'rows' else SUMMARY_FIELDS
        require(req['fields'] and set(req['fields']) <= set(allowed))
        rows = [row for row in table['rows'] if (req['customer_id'] is None or row['customer_id'] == req['customer_id'])
                and (req['month'] is None or row['month'] == req['month'])]
        random.Random(req['seed']).shuffle(rows)
        data = aggregate(rows) if req['operation'] == 'aggregate' else sorted(
            rows, key=lambda row: tuple(row[k] for k in SPEC['auxiliary_data']['ordering']))
        data = [{field: row[field] for field in req['fields']} for row in data]
    require(len(data) <= req['max_rows'])
    result = {'schema': 'arcade-context-reduce/1', 'version': AUX['version'],
              'data_id': req['data_id'], 'operation': req['operation'], 'data': data,
              'data_sha256': hashlib.sha256(encoded(data)).hexdigest(), 'generation_attempts': 0}
    require(len(encoded(result)) + 1 <= req['max_bytes'])
    return result


def measure():
    """Actual offline timings and denominators; never a model quality report."""
    tables = []
    for table in AUX['tables']:
        for seed in SPEC['seeds']:
            started = time.perf_counter_ns()
            raw = execute(request(table['id'], 'rows', seed=seed))['data']
            reduced = execute(request(table['id'], seed=seed))['data']
            # Gold is independently recomputed from the complete raw arm.
            gold = [{'customer_id': c, 'month': m, 'row_count': len(selected),
                     'amount_count': sum(row['amount_cents'] is not None for row in selected),
                     'amount_cents': sum(row['amount_cents'] or 0 for row in selected),
                     'lead_count': sum(row['lead_count'] for row in selected)}
                    for c, m in sorted({(row['customer_id'], row['month']) for row in raw})
                    for selected in [[row for row in raw if (row['customer_id'], row['month']) == (c, m)]]]
            require(gold == reduced)
            tables.append({'data_id': table['id'], 'seed': seed, 'row_denominator': len(raw),
                           'amount_denominator': sum(row['amount_cents'] is not None for row in raw),
                           'amount_cents': sum(row['amount_cents'] or 0 for row in raw),
                           'lead_count': sum(row['lead_count'] for row in raw),
                           'gold_equal': True, 'raw_bytes': len(encoded(raw)), 'summary_bytes': len(encoded(reduced)),
                           'elapsed_ns': time.perf_counter_ns() - started})
    retrieval = [execute(request(q['id'], arm, fields=[]))['data'][0]
                 for arm in ('direct', 'broad') for q in AUX['retrieval']['queries']]
    return {'kind': 'offline-public-synthetic-measurement', 'protocol_version': SPEC['version'],
            'auxiliary_sha256': hashlib.sha256(encoded(AUX)).hexdigest(),
            'tables': tables, 'table_comparisons': 6, 'retrieval': retrieval,
            'retrieval_queries_per_arm': 6, 'relevant_queries_per_arm': 5,
            'no_relevant_queries_per_arm': 1, 'generation_attempts': 0,
            'limits': 'Program/corpus correctness only; no model quality, token savings, seed variance or OS isolation inference.'}


def strict_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', required=True)
    args = parser.parse_args(argv)
    try:
        path = Path(args.request)
        require(path.stat().st_size <= 4096)
        try:
            req = json.loads(path.read_bytes(), object_pairs_hook=strict_object)
        except RecursionError:
            # A deeply nested request can exhaust the decoder before schema validation.
            raise ValueError("Invalid nesting") from None
        result = execute(req)
        sys.stdout.buffer.write(encoded(result) + b'\n')
        return 0
    except (OSError, ValueError, TypeError, LookupError, AttributeError):
        print('{"error":"Public auxiliary request refused"}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
