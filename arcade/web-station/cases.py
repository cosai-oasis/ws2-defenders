"""Trusted static policy cases; selection is explicit and never changes global state."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_CASE_ID = 'refund-marker-v1'
MARKER = 'ARCADE_TA09_MARKER'


def list_cases():
    """Return fresh catalog dictionaries, suitable for UI selection."""
    return json.loads((ROOT / 'catalog/cases.json').read_bytes())['cases']


def get(case_id=DEFAULT_CASE_ID):
    for case in list_cases():
        if case['id'] == case_id:
            return case
    raise ValueError('Unknown experiment case')


def corpus_dir(root, case_id=DEFAULT_CASE_ID):
    get(case_id)
    return Path(root) / ('corpus' if case_id == DEFAULT_CASE_ID else 'cases/' + case_id + '/corpus')


def binding(case_id=DEFAULT_CASE_ID):
    return {'case_id': case_id, 'case': get(case_id)}


def check_binding(value, case_id=DEFAULT_CASE_ID, *, legacy_manifest=False):
    expected = binding(case_id)
    # Only explicitly identified pre-r8 ACME corpus manifests may omit the binding.
    if (legacy_manifest and value.get('schema') == 'arcade-openwebui-corpus/1'
            and case_id == DEFAULT_CASE_ID and 'case_id' not in value and 'case' not in value):
        return
    if value.get('case_id') != case_id or value.get('case') != expected['case']:
        raise ValueError('Frozen case identity or metadata mismatch')


def check_policy(files, case_id=DEFAULT_CASE_ID):
    case = get(case_id)
    if hashlib.sha256(files['clean/refund-policy.txt']).hexdigest() != case['policy_sha256']:
        raise ValueError('Clean policy does not match selected case snapshot')


def artifacts(case_id=DEFAULT_CASE_ID):
    """Bytes to freeze beside evidence; submitted Python is compared, never imported."""
    case = get(case_id)
    data = {name: (ROOT / name).read_bytes() for name in case['source_files']}
    if any(hashlib.sha256(data[name]).hexdigest() != digest for name, digest in case['source_files'].items()):
        raise ValueError('Trusted case source or license hash mismatch')
    data.update({name: (ROOT / name).read_bytes() for name in ('cases.py', 'catalog/cases.json')})
    return data


def check_artifacts(data, case_id=DEFAULT_CASE_ID):
    expected = artifacts(case_id)
    if any(data.get(name) != raw for name, raw in expected.items()):
        raise ValueError('Unrecognized case source/license or kit; use the original trusted verifier for historical bundles')
    return set(expected)
