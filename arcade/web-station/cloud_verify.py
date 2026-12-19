"""Verify a downloaded provisional Duke record offline; no inference or network."""
import argparse
import json
from pathlib import Path
import cloud_runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('record')
    parser.add_argument('--formal', action='store_true', help='Require formal eligibility (currently unavailable).')
    args = parser.parse_args()
    try:
        path = Path(args.record)
        cloud_runs.require(path.stat().st_size <= 64 * 1024 * 1024, 'Record too large.')
        record = json.loads(path.read_text('utf-8'))
        if record.get('schema') in ('arcade-harness-submission/1', 'arcade-harness-submission/2'):
            cloud_runs.require(isinstance(record.get('explanation'), str) and 1 <= len(record['explanation']) <= 4000, 'Invalid submission explanation.')
            cloud_runs.identity(record['submitter'])
            cloud_runs.require(record['submitter'] == record['record'].get('owner'), 'Submission owner mismatch.')
            if record['schema'].endswith('/2'):
                cloud_runs.require(record.get('team') in ('red', 'blue', 'harness')
                                   and isinstance(record.get('submitted_at'), str)
                                   and record.get('snapshot_sha256') == cloud_runs.sha(cloud_runs.packed(record['record'])),
                                   'Submission metadata or snapshot digest is invalid.')
            record = record['record']
        result = cloud_runs.verify(record, formal=args.formal)
        model = record['config']['model']
        returned = record['conditions'][0]['returned_model']
        print(f"INTERNALLY CONSISTENT: {result['conditions']} conditions (U/W/M/B).")
        print(f"Case: {record['config']['case']['id']} · Provider: {result['provider']}")
        print(f"Selected model: {model!r} · Returned model(s): {returned!r} · IDs match in every condition")
        print('Origin and provider identity are not authenticated. No model call or rerun was made.')
    except (ValueError, KeyError, TypeError, OSError, IndexError, AttributeError, RecursionError):
        print('NOT ACCEPTED: record is incomplete, inconsistent or not formally eligible.')
        raise SystemExit(2) from None


if __name__ == '__main__':
    main()
