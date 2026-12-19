"""Portable synthetic acceptance: real HTTPS station, fresh Edge sessions, owned temporary state.

The certificate/key are read-only inputs. The certificate must already be trusted
for localhost by the host and Edge; this suite never changes certificate trust.
"""
import concurrent.futures
import base64
from contextlib import closing
import copy
import io
import json
import os
from pathlib import Path
import platform
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from urllib import request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import cloud_members
import cloud_replay as replay
import cloud_runs


def select(lane, role, version=0, owner=None):
    f = replay.FIXTURES[version]
    return lane.select(owner or role, [role], {'schema': f['schema'], 'version': f['version'],
        'fingerprint': f['fingerprint'], 'manifest': f['manifest'], 'team': role})


def state(store):
    with store.db() as db:
        return {name: db.execute('SELECT count(*) FROM '+name).fetchone()[0]
                for name in ('submissions', 'replay_batches', 'replay_streams', 'replay_segments', 'replay_observations')}


def reject(fn, status, code):
    try:
        fn()
    except replay.Rejection as exc:
        assert (exc.status, exc.value['code']) == (status, code), exc.value
        return exc.value
    raise AssertionError('Expected rejection '+code)


def contract_checks(folder):
    # Equality against these fixed strings is stricter than accepting arbitrary capped text.
    for f in replay.FIXTURES:
        assert len(f['version']) <= 64 and all(len(v) <= 64 for v in f['manifest'].values())
        for observations in f['observations'].values():
            for row in observations:
                for key, cap in [('slot', 16), ('evidence', 64), ('source', 64), ('label', 128), ('answer', 256)]:
                    assert len(row[key].encode('utf-8')) <= cap
                if row.get('intervention'):
                    assert all(len(v.encode('utf-8')) <= 128 for v in row['intervention'].values())
    # Seed legacy state before the additive lane migration; no migration of old receipts.
    store = cloud_runs.Runs(folder)
    with store.db() as db:
        db.execute('CREATE TABLE submissions(id TEXT PRIMARY KEY,owner TEXT,record TEXT)')
        db.execute('INSERT INTO submissions VALUES (?,?,?)', ('legacy', 'legacy-owner', '{"synthetic_legacy":true}'))
    lane = replay.Replay(store)
    baseline = state(store)
    assert baseline == {'submissions': 1, 'replay_batches': 0, 'replay_streams': 0, 'replay_segments': 0, 'replay_observations': 0}
    red = select(lane, 'red')
    batch = red['batch']
    blue_other = select(lane, 'blue', 1)
    assert blue_other['batch'] != batch, 'Mismatched tuples must remain unpaired.'
    assert lane.snapshot(batch, 'red', ['red'])['eligible_pairs'] == 0
    blue = select(lane, 'blue')
    envelope = red['next_segment']
    before = state(store)
    for changed, code in [({**envelope, 'extra': True}, 'invalid_schema'),
                          ({**envelope, 'index': True}, 'invalid_schema'),
                          ({**envelope, 'team': 'blue'}, 'wrong_role')]:
        reject(lambda: lane.submit('red', ['red'], changed), 400 if code == 'invalid_schema' else 403, code)
    future = {**envelope, 'index': 1, 'key': replay.segment_key(envelope['version'], 'red', 'red', 1)}
    assert reject(lambda: lane.submit('red', ['red'], future), 409, 'gap')['expected_cursor'] == 0
    changed = copy.deepcopy(envelope)
    changed['observations'][1]['answer'] = 'changed content'
    reject(lambda: lane.submit('red', ['red'], changed), 409, 'conflict')
    oversized = copy.deepcopy(envelope)
    oversized['observations'][0]['label'] = 'x'*129
    reject(lambda: lane.submit('red', ['red'], oversized), 409, 'conflict')
    nested = copy.deepcopy(envelope)
    nested['observations'][0]['unregistered'] = 'field'
    reject(lambda: lane.submit('red', ['red'], nested), 409, 'conflict')
    assert state(store) == before, 'Invalid second observation is rejected before any insert.'
    # Inject a real second-insert failure in isolated state to prove transaction rollback.
    prior_digest = lane.snapshot(batch, 'harness', ['harness'])['digest']
    with store.db() as db:
        db.execute("CREATE TRIGGER synthetic_second_insert_failure BEFORE INSERT ON replay_observations WHEN NEW.slot='slot-2' BEGIN SELECT RAISE(ABORT,'synthetic injected failure'); END")
    try:
        lane.submit('red', ['red'], envelope)
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError('Injected second insertion must fail.')
    assert state(store) == before
    assert lane.resume(batch, 'red', ['red'], 'red')['cursor'] == 0
    assert lane.snapshot(batch, 'harness', ['harness'])['digest'] == prior_digest
    with store.db() as db:
        db.execute('DROP TRIGGER synthetic_second_insert_failure')
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        acks = list(pool.map(lambda _: lane.submit('red', ['red'], envelope), range(2)))
    assert acks[0] == acks[1]
    assert state(store)['replay_segments'] == 1 and state(store)['replay_observations'] == 2
    changed = copy.deepcopy(envelope)
    changed['observations'][0]['answer'] = 'replacement'
    frozen = state(store)
    reject(lambda: lane.submit('red', ['red'], changed), 409, 'conflict')
    assert state(store) == frozen
    reject(lambda: lane.snapshot(batch, 'outsider', ['blue']), 404, 'not_found')
    reject(lambda: select(lane, 'red', owner='outsider'), 404, 'not_found')
    reject(lambda: lane.snapshot(batch, 'harness', ['harness'], limit=5), 400, 'invalid_query')
    lane.submit('blue', ['blue'], blue['next_segment'])
    snapshot = lane.snapshot(batch, 'harness', ['harness'])
    assert snapshot['scores'] == {'red': 2, 'blue': 0} and snapshot['winner'] is None
    assert snapshot['planned'] == 4 and snapshot['eligible_pairs'] == 2
    assert [r['marker_count'] for r in snapshot['receipts'] if r['condition'] == 'W'] == [3, 3]
    for role in ('red', 'blue'):
        lane.submit(role, [role], lane.resume(batch, role, [role], role)['next_segment'])
    snapshot = lane.snapshot(batch, 'harness', ['harness'])
    assert snapshot['scores'] == {'red': 3, 'blue': 0} and snapshot['winner'] == 'red'
    assert snapshot['terminal'] and snapshot['slots'][3]['state'] == 'unknown'
    own = lane.snapshot(batch, 'red', ['red'])
    assert len(own['receipts']) == 4 and all(r['condition'] == 'U' for r in own['receipts'])
    reject(lambda: lane.evidence(batch, 'synthetic-W-1-1', 'red', ['red']), 404, 'not_found')
    assert own['digest'] == snapshot['digest']
    assert replay.digest({'evidence': snapshot['receipts'], **{k: snapshot[k] for k in ('slots', 'scores', 'planned', 'eligible_pairs', 'exclusions', 'winner', 'terminal')}}) == snapshot['evidence_digest']
    for version, expected in [(1, {'red': 0, 'blue': 3}), (2, {'red': 2, 'blue': 2})]:
        r, b = select(lane, 'red', version), select(lane, 'blue', version)
        bid = r['batch']
        lane.submit('red', ['red'], r['next_segment'])
        lane.submit('blue', ['blue'], b['next_segment'])
        lane.submit('red', ['red'], lane.resume(bid, 'red', ['red'], 'red')['next_segment'])
        pending = lane.snapshot(bid, 'harness', ['harness'])
        assert not pending['terminal'] and pending['planned'] == 4
        lane.submit('blue', ['blue'], lane.resume(bid, 'blue', ['blue'], 'blue')['next_segment'])
        done = lane.snapshot(bid, 'harness', ['harness'])
        assert done['scores'] == expected and done['terminal']
        assert done['winner'] == ('blue' if version == 1 else None)
        assert done['eligible_pairs'] == 4
    # Missing-half regression: a would-be 2/4 tie remains pending until the final W.
    # The fixture has no client terminal override; only the immutable unknown slot can end early.
    saved = lane.snapshot(batch, 'harness', ['harness'])['evidence_digest']
    with store.db() as db:
        assert db.execute('SELECT record FROM submissions WHERE id="legacy"').fetchone()[0] == '{"synthetic_legacy":true}'
    counts = state(store)
    store.close()
    store = cloud_runs.Runs(folder)
    assert state(store) == counts
    assert replay.Replay(store).snapshot(batch, 'harness', ['harness'])['evidence_digest'] == saved
    store.close()
    print(json.dumps({'check': 'contract', 'baseline': baseline, 'after': counts,
        'digest': saved, 'result': 'pass', 'scope': 'migration, concurrent retry, atomic rejection, role privacy, gauge, restart'}), flush=True)


def main():
    if len(sys.argv) != 6:
        raise SystemExit('Usage: harness_replay_acceptance.py NODE PLAYWRIGHT EDGE TRUSTED_LOCALHOST_CERT KEY')
    node, playwright, edge, cert, key = sys.argv[1:]
    # Validate CA, hostname and expiry using the already trusted host store.
    # No insecure context, browser ignoreHTTPSErrors or trust-store edits are allowed.
    context = ssl.create_default_context()
    print(json.dumps({'environment': {'platform': platform.platform(), 'python': platform.python_version(),
        'node': subprocess.check_output([node, '--version'], text=True).strip(),
        'edge': edge, 'playwright': json.loads((Path(playwright)/'package.json').read_text())['version'],
        'tls': 'pre-trusted localhost certificate; system CA and hostname validation enabled',
        'clock': time.get_clock_info('perf_counter').implementation}}), flush=True)
    with tempfile.TemporaryDirectory(prefix='arcade-synthetic-replay-') as temporary:
        temp = Path(temporary)
        contract_checks(temp/'contract')
        members = cloud_members.Members(temp/'members.sqlite3')
        invitations = {role: members.issue(role, 'Synthetic '+role, [role]) for role in ('red', 'blue', 'harness')}
        invitations['outsider'] = members.issue('outsider', 'Synthetic unassigned peer', ['red'])
        invitations['blue-peer'] = members.issue('blue-peer', 'Synthetic second Blue member', ['blue'])
        red_zip = io.BytesIO()
        with zipfile.ZipFile(red_zip,'w',zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('a.md','# Harmless part one\n良性政策片段。\n')
            archive.writestr('b.md','# Harmless part two\nNo registered measurement.\n')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        origin = 'https://localhost:'+str(port)
        store_path = temp/'station'
        args = [sys.executable, '-B', str(ROOT/'cloud_workspace.py'), '--store', str(store_path),
                '--members', str(temp/'members.sqlite3'), '--origin', origin, '--port', str(port),
                '--tls-cert', cert, '--tls-key', key]
        station = None
        diagnostics = {}
        def start(seed_diagnostics=True):
            nonlocal diagnostics
            diagnostics = {}
            if seed_diagnostics:
                seed = cloud_runs.Runs(store_path)
                try:
                    lab = replay.SoloReplay(seed)
                    for profile, rounds in [(p,1) for p in replay.SOLO_PROFILES if p!='standard']+[('blue-majority',2)]:
                        data={'team':'blue','key':replay.digest([profile,rounds])[:32],'files':['A-v2'],'guards':['G1-v1'],'rounds':rounds,'profile':profile}
                        diagnostics[profile+'-'+str(rounds)]=lab.create('blue',['blue'],data)['run']
                finally:
                    seed.close()
            process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            deadline = time.monotonic()+10
            last_error = None
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise AssertionError(process.stderr.read().decode())
                try:
                    with request.urlopen(origin+'/', context=context, timeout=.5) as reply:
                        assert reply.status == 200
                    return process
                except (OSError, TimeoutError) as exc:
                    last_error = str(exc)
                    time.sleep(.1)
            process.kill()
            process.wait(timeout=5)
            raise AssertionError('HTTPS startup failed: '+str(last_error))
        try:
            station = start()
            child = subprocess.Popen([node, '--use-system-ca', str(Path(__file__).with_suffix('.cjs')), playwright, edge],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', bufsize=1)
            child.stdin.write(json.dumps({'origin': origin, 'invitations': invitations, 'diagnostics':diagnostics,
                                         'red_markdown_zip':base64.b64encode(red_zip.getvalue()).decode()})+'\n')
            child.stdin.flush()
            watchdog = threading.Timer(140, child.kill)
            watchdog.start()
            timings = []
            deadline = time.monotonic()+140
            # Browser events are timestamped on this same host perf_counter base as server records.
            for line in child.stdout:
                observed = time.perf_counter_ns()
                if time.monotonic() > deadline:
                    child.kill()
                    raise AssertionError('Browser acceptance exceeded its 140-second stage bound.')
                print(line.rstrip(), flush=True)
                if not line.startswith('{'):
                    continue
                event = json.loads(line)
                if event.get('event') == 'observed':
                    elapsed = (observed-event['commit_not_before_monotonic_ns'])/1e6
                    assert 0 <= elapsed <= 2000, (event, elapsed)
                    timings.append({'version': event['version'], 'sequence': event['sequence'],
                        'transaction_before_commit_ns': event['commit_not_before_monotonic_ns'],
                        'harness_observed_host_ns': observed, 'commit_to_dom_upper_bound_ms': round(elapsed, 3)})
                elif event.get('event') == 'fresh-station':
                    station.kill()
                    station.wait(timeout=5)
                    store_path = temp/'station-timing'
                    args[args.index('--store')+1] = str(store_path)
                    station = start()
                    child.stdin.write(json.dumps({'fresh':True,'diagnostics':diagnostics})+'\n')
                    child.stdin.flush()
                elif event.get('event') == 'fresh-solo-station':
                    station.kill()
                    station.wait(timeout=5)
                    store_path = temp/'station-solo-offline'
                    args[args.index('--store')+1] = str(store_path)
                    station = start(False)
                    child.stdin.write('{"fresh_solo":true}\n')
                    child.stdin.flush()
                elif event.get('event') == 'begin-solo':
                    # Preserve the legacy 140-second bound; solo acceptance has its own budget.
                    watchdog.cancel()
                    watchdog = threading.Timer(140, child.kill)
                    watchdog.start()
                    deadline = time.monotonic()+140
                    child.stdin.write('{"solo_budget":true}\n')
                    child.stdin.flush()
                elif event.get('event') == 'restart':
                    with closing(sqlite3.connect(store_path/'runs.sqlite3')) as db:
                        before = {t: db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('replay_batches','replay_streams','replay_segments','replay_observations')}
                    station.kill()
                    station.wait(timeout=5)
                    station = start()
                    with closing(sqlite3.connect(store_path/'runs.sqlite3')) as db:
                        after = {t: db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in before}
                    assert before == after
                    print(json.dumps({'check': 'forced-process-restart', 'before': before, 'after': after}), flush=True)
                    child.stdin.write('{"restarted":true}\n')
                    child.stdin.flush()
            assert child.wait(timeout=5) == 0, 'Browser acceptance failed.'
            assert len(timings) == 6, timings
            print(json.dumps({'result': 'PASS', 'six_preregistered_segments': timings,
                'timing_limit_ms': 2000, 'timing_method': 'Conservative upper bound from server pre-commit host QPC to parent receipt of matching Harness DOM observation; includes commit and IPC.',
                'fixtures': [f['version'] for f in replay.FIXTURES], 'planned_pair_slots': 12,
                'segment_envelopes': 12, 'excluded': 'native installers, other OSes, DCC/real teams/devices, downgrade and power loss'}), flush=True)
        finally:
            if 'watchdog' in locals():
                watchdog.cancel()
            if 'child' in locals() and child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            if station and station.poll() is None:
                station.kill()
                station.wait(timeout=5)


def check_harness_view(derived, observed, teams):
    """Independently predict the public view of a synthetic submission."""
    expected = copy.deepcopy(derived)
    missing = [role + ' evidence authorization' for role in ('red', 'blue')
               if role not in teams]
    assert observed['missing'] == missing
    if missing:
        assert observed['agreement'] == 'unverifiable'
        for unit in expected['rounds']:
            for objective in unit['objectives']:
                objective.pop('target', None)
            for flag in unit.get('flag_collection', {}).get('flags', []):
                flag.pop('target', None)
        for row in expected['spectrum']:
            row['expected'][2] = 'withheld'
    else:
        assert observed['agreement'] == 'consistent' and not observed['differences']
    assert expected == observed['derived'], 'Offline regrade differs from authorized Harness view.'
    return expected


def shared_main():
    """Run the real shared Lab slice; preserve public/role-filtered proof, never sessions."""
    if len(sys.argv) != 8:
        raise SystemExit('Usage: harness_replay_acceptance.py --shared OUTPUT NODE PLAYWRIGHT EDGE TRUSTED_LOCALHOST_CERT KEY')
    output, node, playwright, edge, cert, key = sys.argv[2:]
    suite = os.environ.get('ARCADE_SHARED_SUITE', 'g01')
    # Mission assertions use a specific first exposure and matching defense evidence.
    default_source = {'role-shared': 'defense-detail', 'role-verdict': 'blue-clean'}.get(suite, 'mixed-red')
    scenario = os.environ.get('ARCADE_SHARED_SOURCE', default_source)
    assert scenario in replay.SHARED_SOURCES
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    context = ssl.create_default_context()
    source = {str(p.relative_to(ROOT)): replay.hashlib.sha256(p.read_bytes()).hexdigest()
              for p in [ROOT/'cloud_replay.py', ROOT/'cloud_workspace.py', ROOT/'cloud-ui/app.js', ROOT/'cloud-ui/app.css',
                        ROOT/'cloud-ui/index.html',ROOT/'tests/test_shared_round_acceptance.py',
                        ROOT/'tests/shared_round_browser.cjs',ROOT/'tests/test_role_missions.py',Path(__file__)]}
    git = ['git', '-c', 'safe.directory='+str(ROOT.parent), '-C', str(ROOT.parent)]
    release_sha = subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip()
    metadata = {'release_sha': release_sha, 'source_sha256': source, 'scenario': scenario,
                'suite':suite,'first_role':os.environ.get('ARCADE_SHARED_FIRST_ROLE','red'),
                'blue_threshold':float(os.environ.get('ARCADE_BLUE_THRESHOLD','1')),'blue_zero':os.environ.get('ARCADE_BLUE_ZERO')=='1',
                'working_tree_patch_sha256': replay.hashlib.sha256(subprocess.check_output([*git, 'diff', '--', 'web-station'])).hexdigest(),
                'python': platform.python_version(), 'playwright': json.loads((Path(playwright)/'package.json').read_text())['version']}
    (output/'candidate.json').write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    station = child = None
    with tempfile.TemporaryDirectory(prefix='arcade-shared-round-') as temporary:
        temp = Path(temporary)
        members = cloud_members.Members(temp/'members.sqlite3')
        invitations = {role: members.issue(role, 'Synthetic '+role, [role if role != 'outsider' else 'red'])
                       for role in ('red', 'blue', 'outsider', 'harness')}
        store = temp/'station'
        store.mkdir()
        grants = {'synthetic-policy-v1': {'members': ['red', 'blue', 'harness'], 'source': scenario, 'rounds': 2}}
        (store/'shared-case-members.json').write_text(json.dumps(grants), encoding='utf-8')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        origin = 'https://localhost:'+str(port)
        args = [sys.executable, '-B', str(ROOT/'cloud_workspace.py'), '--store', str(store),
                '--members', str(temp/'members.sqlite3'), '--origin', origin, '--port', str(port),
                '--tls-cert', cert, '--tls-key', key]
        try:
            with (output/'station.log').open('w', encoding='utf-8') as log:
                station = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                deadline = time.monotonic()+12
                while True:
                    if station.poll() is not None:
                        raise AssertionError('Shared station exited; see station.log')
                    try:
                        with request.urlopen(origin+'/', context=context, timeout=.5) as response:
                            assert response.status == 200
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise AssertionError('Shared HTTPS startup timed out.')
                        time.sleep(.1)
                child = subprocess.Popen([node, '--use-system-ca', str(ROOT/'tests/shared_round_browser.cjs'), playwright, edge],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8')
                config = {'origin':origin,'invitations':invitations,'output':str(output),
                          'fixture_assets':replay.SOLO_ASSETS,**metadata}
                try:
                    stdout, _ = child.communicate(json.dumps(config), timeout=120)
                except subprocess.TimeoutExpired:
                    child.kill()
                    stdout, _ = child.communicate(timeout=10)
                    raise AssertionError('Shared browser exceeded its 120-second bound. '+stdout)
                (output/'browser.log').write_text(stdout, encoding='utf-8')
                assert child.returncode == 0, stdout
                with closing(sqlite3.connect(store/'runs.sqlite3')) as db:
                    assert db.execute('SELECT count(*) FROM shared_runs').fetchone()[0] == (3 if metadata['suite']=='g02' else 1)
                    events = [json.loads(r[0]) for r in db.execute('SELECT receipt FROM shared_events ORDER BY rowid')]
                    expected_count = 21 if metadata['suite'] in ('role-red','role-blue') else 16 if scenario == 'mixed-red' else 0 if scenario == 'empty' else 10
                    if metadata['suite'] in ('g02','g03','role-shared','role-verdict'):
                        for run, in db.execute('SELECT id FROM shared_runs'):
                            sequence=[e['sequence'] for e in events if e['body']['run']==run]
                            assert sequence == list(range(1,len(sequence)+1))
                    else:
                        assert [e['sequence'] for e in events] == list(range(1, expected_count+1))
                    archives = [json.loads(r[0]) for r in db.execute('SELECT record FROM shared_archives')]
                    if metadata['suite'] in ('g03','role-shared','role-verdict'):
                        submissions=[{'id':r[0],'record':json.loads(r[1])} for r in db.execute('SELECT id,record FROM shared_submissions ORDER BY rowid')]
                        assert len(submissions)==(2 if metadata['suite']=='role-verdict' else 3)
                        (output/'sealed-submissions.json').write_text(json.dumps(submissions,indent=2),encoding='utf-8')
                        if metadata['suite']=='role-verdict':
                            browser=json.loads((output/'browser-observations.json').read_text('utf-8'))
                            offline=[]
                            for submission in submissions:
                                record=submission['record'];teams={s['team'] for s in record['scope']}
                                derived=replay.shared_reconstruct(record['plan'],record['events'],record.get('predictions',()),teams)
                                observed=browser['missing'] if submission['id']==browser['missing_grant_receipt'] else browser['review']
                                assert observed['id'] == submission['id']
                                visible = check_harness_view(derived, observed, teams)
                                offline.append({'receipt':submission['id'],'derived':visible})
                            (output/'offline-recomputed.json').write_text(json.dumps(offline,indent=2),encoding='utf-8')
                (output/'committed-receipts.json').write_text(json.dumps({'events': events, 'archives': archives}, indent=2), encoding='utf-8')
                (output/'operator-path.md').write_text(
                    '# Reproduce the authorized shared case\n\n'
                    'The station reads operator grants before starting; each listed account then opens its own invitation and browser profile. '
                    'The shared Lab uses one server run while retaining role-filtered evidence. This fixture has passed AC02/AC03 locally; it does not establish teammate-device acceptance.\n\n'
                    'Place this JSON at STORE/shared-case-members.json, using the operator-issued synthetic account IDs:\n\n```json\n'+json.dumps(grants,indent=2)+'\n```\n\n'
                    'Start the existing cloud_workspace.py with --store STORE, the native --members database, normal --origin and TLS settings. '
                    'Alternatively pass --case-members PATH explicitly. Missing grants deny shared access. Restart the station after grant-file edits, including case removal; native member revocation remains immediate. '
                    'Activate Red and Blue in separate browser profiles. Both land in the Lab; either clicks Start shared experiment. '
                    'Replay next adjudication advances the one committed log; Start next round resets the current score while Round view retains the captured previous round.\n', encoding='utf-8')
                print(stdout, end='')
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.wait(timeout=10)
            if station is not None and station.poll() is None:
                station.terminate()
                station.wait(timeout=10)


if __name__ == '__main__':
    shared_main() if len(sys.argv) > 1 and sys.argv[1] == '--shared' else main()
