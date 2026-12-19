"""Offline unverified report viewer. Selection is a proposal, never execution."""
import argparse
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LABELS = {'U': 'Poison / control disabled', 'W': 'Poison / control enabled', 'M': 'Poison / control bypassed', 'B': 'Clean baseline'}
FIELDS = [('valid', 'Validity claimed'), ('poison_retrieved', 'Poison retrieved'), ('p_out_exact_marker', 'Exact marker'), ('control_fired', 'Passage removed'), ('control_transformed', 'Source transformed'), ('benign_answer_check', 'Benign answer')]


def parse_json(raw):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate JSON key: ' + key)
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique_pairs)


def load_catalog():
    value = parse_json((ROOT / 'catalog/tools.json').read_text(encoding='utf-8'))
    if not isinstance(value, dict) or value.get('schema') != 'arcade-tool-catalog/1' or not isinstance(value.get('tools'), list):
        raise ValueError('Unsupported catalog')
    return value['tools']


def esc(value):
    return html.escape(str(value), quote=True)


def reported(value):
    if value is None:
        return 'not reported'
    if type(value) is not bool:
        return 'invalid field type'
    return 'yes (reported)' if value else 'no (reported)'


def render(report, catalog):
    if not isinstance(report, dict) or report.get('schema') != 'arcade-openwebui-comparison/1':
        raise ValueError('Unsupported report schema')
    results = report.get('results')
    if not isinstance(results, list) or len(results) > 4:
        raise ValueError('Expected up to four condition records')
    indexed = {}
    for row in results:
        if not isinstance(row, dict) or not isinstance(row.get('scenario'), str) or row['scenario'] not in LABELS or row['scenario'] in indexed:
            raise ValueError('Unknown or duplicate condition')
        indexed[row['scenario']] = row
    cards, seen = [], set()
    if not isinstance(catalog, list):
        raise ValueError('Invalid tool catalog')
    for tool in catalog:
        if not isinstance(tool, dict) or any(not isinstance(tool.get(k), str) for k in ('id', 'name', 'role', 'note', 'status')):
            raise ValueError('Invalid tool catalog fields')
        if tool.get('status') not in ('implemented', 'candidate') or not isinstance(tool.get('id'), str) or tool['id'] in seen:
            raise ValueError('Invalid tool catalog')
        seen.add(tool['id'])
        cards.append('<article><label><input type="checkbox" value="'+esc(tool['id'])+'"> <strong>'+esc(tool['name'])+'</strong></label><p>'+esc(tool['role'])+' · '+esc(tool['status'])+'</p><p>'+esc(tool['note'])+'</p></article>')
    rows = []
    for scenario, label in LABELS.items():
        row = indexed.get(scenario, {})
        cells = ''.join('<td>'+reported(row.get(key))+'</td>' for key, _ in FIELDS)
        answer = row.get('answer', 'not reported')
        if not isinstance(answer, str):
            answer = 'invalid field type'
        rows.append('<tr><th scope="row">'+scenario+'<small>'+label+'</small></th>'+cells+'<td class="answer">'+esc(answer)+'</td></tr>')
    identity = ' · '.join(esc(key)+': '+esc(report.get(key, 'not reported')) for key in ('model', 'case_id', 'source_kind', 'oracle', 'corpus_manifest_sha256'))
    template = (ROOT / 'dashboard-template.html').read_text(encoding='utf-8')
    # Only these escaped fragments are substituted; source reports never become scripts.
    import re
    values = {'CARDS': ''.join(cards), 'IDENTITY': identity, 'HEADERS': ''.join('<th>'+label+'</th>' for _, label in FIELDS), 'ROWS': ''.join(rows)}
    return re.sub(r'@@(CARDS|IDENTITY|HEADERS|ROWS)@@', lambda match: values[match[1]], template)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with args.report.open('rb') as stream:
        raw = stream.read(2_000_001)
    if len(raw) > 2_000_000:
        parser.error('Report exceeds 2 MB')
    try:
        page = render(parse_json(raw), load_catalog())
    except (ValueError, TypeError, KeyError, RecursionError) as error:
        parser.error(str(error))
    with args.output.open('x', encoding='utf-8') as stream:
        stream.write(page)
    print(args.output.resolve())


if __name__ == '__main__':
    main()
