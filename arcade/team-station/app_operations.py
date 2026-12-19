"""Desktop actions reuse the installed experiment and intake implementations."""
import json
import os
from pathlib import Path
import shutil
import uuid
import zipfile
from urllib.request import Request

import collect_results
import experiment
import gateway
import keyword_preview
import station
import team_setup
import check_environment
import cases

ROOT = Path(__file__).resolve().parent


def installed_models():
    metadata = check_environment.host_metadata()
    models, unavailable = {}, []
    for item in metadata['tags']['models']:
        name = item['name']
        if item.get('remote_model') or item.get('remote_host'): continue
        request = Request('http://127.0.0.1:11434/api/show',
                          data=json.dumps({'model': name}).encode(), headers={'Content-Type': 'application/json'})
        try:
            with gateway.LOCAL_HTTP.open(request, timeout=10) as response: details = json.load(response)
            limits = [v for k, v in details.get('model_info', {}).items()
                      if k.endswith('.context_length') and type(v) is int and v > 1024]
            models[name] = {'capabilities': details.get('capabilities', []),
                            'context_limit': min(limits) if limits else None}
        except (OSError, ValueError): unavailable.append(name)
    return {'version': metadata['version']['version'], 'models': models, 'unavailable': unavailable}


def context_choices(model):
    limit = model.get('context_limit')
    values = [2048, 4096, 8192, 16384, 32768, 65536, 131072]
    return [str(n) for n in values if limit is None or n <= limit]


def consent(phrase):
    if phrase != 'RUN LIVE':
        raise ValueError('Type RUN LIVE and reserve this station before real model actions')


def live_station():
    machine = station.Station(ROOT)
    owned = machine.ownership('Preflight')
    mode = machine.command('exec', owned['evidence'], 'python', '-B', '-c',
                           'import os; print(os.environ.get("ARCADE_LIVE", "0"))')
    if mode != '1': raise ValueError('Enable LIVE on this verified station first')


def pull_model(name, phrase):
    consent(phrase)
    if not name or not isinstance(name, str) or len(name) > 150 or any(x.isspace() for x in name):
        raise ValueError('Enter the agreed Ollama model tag')
    if (ROOT / 'model-pins.json').exists():
        raise ValueError('Models are already pinned; do not update an existing experiment profile')
    body = json.dumps({'model': name, 'stream': True}).encode()
    with gateway.LOCAL_HTTP.open(Request('http://127.0.0.1:11434/api/pull', data=body,
                                headers={'Content-Type': 'application/json'}), timeout=1800) as response:
        result = {}
        for line in response:
            result = json.loads(line)
            if 'error' in result: raise ValueError('Model download failed; inspect Ollama locally')
    if result.get('status') != 'success':
        raise ValueError('Model download did not finish; inspect Ollama before retrying')
    return 'Model downloaded; refresh installed models'


def client(token):
    if not isinstance(token, str) or not token.strip():
        raise ValueError('Enter your local Open WebUI API key')
    if any(c.isspace() for c in token.strip()): raise ValueError('API key must not contain whitespace')
    return experiment.Client(token.strip())


def import_corpus(token, phrase, case_id='refund-marker-v1'):
    consent(phrase)
    live_station()
    return str(experiment.import_corpus(client(token), case_id=case_id))


def corpus_case(corpus, case_id):
    if not corpus or not Path(corpus).is_dir(): raise ValueError('Import or choose a frozen corpus folder first')
    manifest = collect_results.strict_json((Path(corpus) / 'manifest.json').read_bytes())
    if not isinstance(manifest, dict): raise ValueError('Invalid frozen corpus manifest')
    case_id = manifest.get('case_id', cases.DEFAULT_CASE_ID) if case_id is None else case_id
    cases.check_binding(manifest, case_id, legacy_manifest=True)
    return case_id


def provision(token, corpus, phrase, case_id=None):
    consent(phrase)
    corpus_case(corpus, case_id)
    live_station()
    return team_setup.provision(client(token), corpus, apply=True)


def compare(token, corpus, phrase, case_id=None):
    consent(phrase)
    case_id = corpus_case(corpus, case_id)
    live_station()
    pins = json.loads((ROOT / 'model-pins.json').read_text(encoding='utf-8'))
    return str(experiment.compare(client(token), corpus, pins['chat_model'], case_id=case_id))


def keyword(phrase, case_id='refund-marker-v1'):
    consent(phrase)
    live_station()
    return str(keyword_preview.run(ROOT, True, True, case_id=case_id))


def metadata(member, team, station_id, case_id='refund-marker-v1'):
    value = {'schema': 'arcade-team-submission/1', 'member_id': member, 'team': team,
             'station_id': station_id, 'platform': __import__('platform').system().lower() + '-' + __import__('platform').machine().lower(),
             'case_id': case_id}
    collect_results.validate_metadata(value)
    return value


def bundle_metadata(bundle, member, team, station_id):
    data = collect_results.load_bundle(bundle)
    report = collect_results.strict_json(data.get('report.json', b'{}'))
    return metadata(member, team, station_id, report.get('case_id', 'refund-marker-v1'))


def install_builtin_control(control_id):
    if control_id not in ('phrase-filter', 'spotlight-datamark'):
        raise ValueError('Choose one of the implemented Blue controls')
    return install_control(ROOT / 'controls' / (control_id + '.json'))


def verify(bundle, submission):
    data = collect_results.load_bundle(bundle)
    return verify_data(data, submission)


def verify_data(data, submission):
    collect_results.validate_metadata(submission)
    report = collect_results.strict_json(data.get('report.json', b'{}'))
    if report.get('target_id') != keyword_preview.TARGET:
        return collect_results.validate(data, submission)
    # load_bundle has already rejected traversal, links, duplicate paths and secrets.
    result = keyword_preview.verify_data(data, case_id=submission['case_id'])
    return {'valid_comparison': result['valid_comparison'], 'target_id': keyword_preview.TARGET,
            'case_id': submission['case_id'], 'formal_signoff': False, 'exploratory_only': True, 'report': result}


def export(bundle, submission, destination):
    # Intake validates paths, hashes, source identity and redacts forbidden secrets before export.
    data = collect_results.load_bundle(bundle)
    receipt = verify_data(data, submission)
    if receipt.get('valid_comparison') is not True:
        raise ValueError('Comparison is invalid; keep its evidence for diagnosis, not a validated submission')
    target = Path(destination) / ('submission-' + uuid.uuid4().hex)
    target.mkdir()
    with zipfile.ZipFile(target / 'comparison.zip', 'x', zipfile.ZIP_DEFLATED) as archive:
        for name, raw in data.items():
            archive.writestr(name, raw)
    station.exclusive_json(target / 'submission.json', submission)
    station.exclusive_json(target / 'verification.json', receipt)
    template = ROOT / 'handoff-templates' / (submission['team'].upper() + '-NOTE.example.md')
    if template.is_file():
        shutil.copyfile(template, target / (submission['team'].upper() + '-NOTE.md'))
    return str(target)


def intake(bundle, submission_file):
    data = collect_results.load_bundle(bundle)
    if collect_results.strict_json(data.get('report.json', b'{}')).get('target_id') == keyword_preview.TARGET:
        submission = collect_results.strict_json(Path(submission_file).read_bytes())
        destination = ROOT / 'state' / 'keyword-intake'
        destination.mkdir(parents=True, exist_ok=True)
        return export(bundle, submission, destination)
    destination = collect_results.intake_directory(ROOT / 'state' / 'harness-intake')
    return collect_results.ingest(Path(bundle), Path(submission_file), destination)


def install_control(path):
    value = collect_results.strict_json(Path(path).read_bytes())
    gateway.validate_control(value)
    machine = station.Station(ROOT)
    machine.ownership('Stop')
    if machine.command('ps', '-q', '--filter', 'label=com.docker.compose.project=' + machine.project):
        raise ValueError('Stop this station before changing the Blue control')
    (ROOT / 'backups').mkdir(exist_ok=True)
    shutil.copyfile(ROOT / 'control.json', ROOT / 'backups' / ('control-' + uuid.uuid4().hex + '.json'))
    temporary = ROOT / ('control-' + uuid.uuid4().hex + '.tmp')
    station.exclusive_json(temporary, value)
    os.replace(temporary, ROOT / 'control.json')
    return 'Blue control installed. Start a new comparison; previous evidence is unchanged'
