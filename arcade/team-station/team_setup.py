"""Owner-run team workspaces with exact grants. No passwords are collected."""
import argparse
import csv
import copy
import getpass
import hashlib
import json
import re
import uuid
from pathlib import Path
from urllib.parse import quote

from experiment import Client, ROOT

TEAMS = ('red', 'blue', 'harness')


def team_grants(gid, writable=False):
    return [{'principal_type': 'group', 'principal_id': gid, 'permission': p}
            for p in (('read', 'write') if writable else ('read',))]


def team_permissions():
    return {'workspace': {'knowledge': True, 'models': False, 'tools': False, 'prompts': False},
            'sharing': {k: False for k in ('models', 'public_models', 'knowledge', 'public_knowledge',
                'prompts', 'public_prompts', 'tools', 'public_tools', 'skills', 'public_skills',
                'notes', 'public_notes', 'folders', 'public_chats', 'open_chats', 'public_calendars')},
            'access_grants': {'allow_users': False, 'allow_groups': False}, 'chat': {'share': False}}


def check_memberships(memberships):
    seen = set()
    for values in memberships.values():
        if seen.intersection(values):
            raise ValueError('Cross-team membership found; reconcile accounts before setup')
        seen.update(values)


def model_id(scenario, model):
    # Register the actual provider route: unregistered bases make a visible child preset unusable.
    return 'ARCADE-' + scenario + '/' + model


def roster(path):
    if not path:
        return []
    reader = csv.DictReader(Path(path).read_text('utf-8-sig').splitlines())
    if reader.fieldnames != ['handle', 'name', 'team']:
        raise ValueError('Roster header must be exactly handle,name,team; never include credentials')
    rows = list(reader)
    seen = set()
    for row in rows:
        handle = row.get('handle', '')
        if not re.fullmatch(r'[a-z][a-z0-9_-]{1,31}', handle) or row.get('team') not in TEAMS or not row.get('name'):
            raise ValueError('Roster requires unique lowercase handle, name and team red/blue/harness')
        if handle in seen:
            raise ValueError('One person/handle must have one team; duplicate roster handle')
        seen.add(handle)
    return rows


def clean_grants(grants):
    return sorted([{k: g[k] for k in ('principal_type', 'principal_id', 'permission')} for g in grants],
                  key=lambda g: (g['principal_type'], g['principal_id'], g['permission']))


def provision(client, corpus, members=None, apply=False, root=ROOT, rebind_key=False, group_map=None, chat_model=None):
    root = Path(root)
    pins = json.loads((root / 'model-pins.json').read_text('utf-8'))
    if 'chat_model' in pins:
        if chat_model is not None and chat_model != pins['chat_model']:
            raise ValueError('Requested chat model differs from the frozen profile')
        chat_model = pins['chat_model']
    elif not chat_model or chat_model not in pins.get('models', {}):
        raise ValueError('Legacy operator: explicitly select a pinned chat model with --chat-model')
    else:
        available = {m['id'] for m in client.call('/api/models')['data']}
        if not all(model_id(s, chat_model) in available for s in 'UWMB'):
            raise ValueError('Selected legacy model has no complete U/W/M/B provider routes')
    manifest = json.loads((Path(corpus) / 'manifest.json').read_text('utf-8'))
    if not manifest.get('complete'):
        raise ValueError('Use a completed frozen corpus import')
    # /auths/ is session-only in 0.12.5; the admin-only users endpoint validates API-key authority.
    users_response = client.call('/api/v1/users/all')
    default_permissions = client.call('/api/v1/users/default/permissions')
    key_fingerprint = hashlib.sha256(client.token.encode()).hexdigest()
    groups = client.call('/api/v1/groups/')
    models = client.call('/api/v1/models/all')
    users = users_response['users'] if 'users' in users_response else users_response['items']
    resolved = []
    for row in members or []:
        email = row['handle'] + '@example.test'
        matches = [u for u in users if u['email'].lower() == email]
        if len(matches) != 1 or matches[0].get('role') != 'user':
            raise ValueError('Create each roster account in Admin Users first, with role User and its synthetic ID')
        resolved.append((row['team'], matches[0]['id']))
    state_path = root / 'state' / 'team-access.json'
    state = json.loads(state_path.read_text('utf-8')) if state_path.exists() else {
        'schema': 'arcade-team-access/1', 'owner_key_sha256': key_fingerprint, 'groups': {}, 'models': {}, 'workspace': None}
    key_changed = state['owner_key_sha256'] != key_fingerprint
    if key_changed and not rebind_key:
        raise ValueError('Administrator key changed; reconcile local provisioning state before retry')
    state.setdefault('workspaces', {})
    if state.get('workspace'):
        state['workspaces'].setdefault('red', state['workspace'])
    if group_map is not None:
        if state['groups'] or set(group_map) != set(TEAMS) or len(set(group_map.values())) != 3:
            raise ValueError('Explicit group adoption requires three unique IDs and no existing managed groups')
        for team, gid in group_map.items():
            matches = [g for g in groups if g['id'] == gid and g['name'] == 'ARCADE-' + team.title()]
            if len(matches) != 1 or client.call('/api/v1/groups/id/' + gid + '/export')['user_ids']:
                raise ValueError('Only explicitly identified empty team groups may be adopted')
        state['groups'] = dict(group_map)

    def checkpoint():
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix('.tmp')
        tmp.write_text(json.dumps(state, indent=2), 'utf-8')
        tmp.replace(state_path)

    # Validate every collision and baseline before the first mutation.
    for team in TEAMS:
        matches = [g for g in groups if g['name'] == 'ARCADE-' + team.title()]
        if len(matches) > 1 or (matches and state['groups'].get(team) != matches[0]['id']):
            raise ValueError('Group name collision or unknown prior operation; inspect existing objects before retry')
        if state['groups'].get(team) and not matches:
            raise ValueError('Managed group changed/deleted; reconcile before retry')
        if matches and matches[0].get('parent_group_id'):
            raise ValueError('Team groups must not inherit another group')
    if any(g.get('parent_group_id') in state['groups'].values() for g in groups):
        raise ValueError('Team groups must not have child groups that inherit access')
    if set(state['models']) - {model_id(s, chat_model) for s in 'UWMB'}:
        raise ValueError('Other managed model presets exist; audit their data and grants before setup')
    for model in (chat_model,):
        for scenario in 'UWMB':
            ident = model_id(scenario, model)
            if any(m['id'] == ident for m in models) and ident not in state['models']:
                raise ValueError('Model preset collision; no existing preset was overwritten')
            if ident in state['models']:
                matches = [m for m in models if m['id'] == ident]
                if len(matches) != 1 or matches[0].get('base_model_id') is not None or not matches[0].get('is_active'):
                    raise ValueError('Managed model target changed or is missing; reconcile explicitly')
                if any(g['permission'] == 'write' or g['principal_id'] == '*' or g['principal_type'] == 'anyone' for g in matches[0]['access_grants']):
                    raise ValueError('Managed model has write/public grants; reconcile explicitly')
                if matches[0].get('meta', {}).get('knowledge') or matches[0].get('params', {}).get('system'):
                    raise ValueError('Shared compute models must not contain team knowledge or system prompts')
    baseline = {}
    all_kb = []
    seen = set()
    page = 1
    total = None
    while True:
        listing = client.call('/api/v1/knowledge/' + (f'?page={page}' if page > 1 else ''))
        if page == 1:
            total = listing['total']
        items = listing['items']
        ids = {kb['id'] for kb in items}
        if (type(total) is not int or total < 0 or listing['total'] != total or len(ids) != len(items)
                or seen.intersection(ids) or len(seen) + len(items) > total or (not items and len(seen) < total)):
            raise ValueError('Knowledge listing changed or is incomplete; retry setup')
        seen.update(ids)
        all_kb.extend(items)
        if len(all_kb) == total:
            break
        page += 1
    for team in TEAMS:
        if team not in state['workspaces'] and any(k['name'] == 'ARCADE ' + team.title() + ' Workspace' for k in all_kb):
            raise ValueError('Working knowledge name collision; reconcile prior operation')
    for kind, ident in manifest['collections'].items():
        kb = client.call('/api/v1/knowledge/' + quote(ident, safe=''))
        grants = kb['access_grants']
        if any(g['permission'] == 'write' or g['principal_id'] == '*' or g['principal_type'] == 'anyone' for g in grants):
            raise ValueError('Frozen baseline has write/public grants; reconcile before adding access')
        baseline[kind] = kb
    memberships = {team: set(client.call('/api/v1/groups/id/' + gid + '/export')['user_ids'])
                   for team, gid in state['groups'].items()}
    check_memberships(memberships)
    team_users = set().union(*memberships.values(), {uid for _, uid in resolved})
    for group in groups:
        if group['id'] not in state['groups'].values():
            if team_users.intersection(client.call('/api/v1/groups/id/' + group['id'] + '/export')['user_ids']):
                raise ValueError('Team member also belongs to an unmanaged group; reconcile inherited access')
    for team, uid in resolved:
        if any(uid in values for other, values in memberships.items() if other != team):
            raise ValueError('User already belongs to another ARCADE team; no changes made')
    workspaces = {}
    for team, ident in state['workspaces'].items():
        workspace = client.call('/api/v1/knowledge/' + ident)
        if team not in TEAMS or ident in manifest['collections'].values() or workspace['name'] != 'ARCADE ' + team.title() + ' Workspace':
            raise ValueError('Working knowledge identity changed; no frozen workspace adoption')
        if any(g['principal_type'] != 'group' or g['principal_id'] not in state['groups'].values()
               for g in workspace['access_grants']):
            raise ValueError('Working knowledge grant drift; remove unexpected access explicitly before setup')
        workspaces[team] = workspace
    plan = {'groups': ['ARCADE-' + t.title() for t in TEAMS], 'model_entries': 4,
            'frozen_baselines': len(baseline), 'baseline_access': 'harness only',
            'workspaces': {t: t + ' read/write only' for t in TEAMS},
            'shared_models': 'compute only; no attached team data',
            'existing_members_to_assign': len(resolved), 'creates_accounts': False,
            'mode': 'apply' if apply else 'dry-run', 'rebind_admin_key': key_changed}
    if not apply:
        return plan
    # Snapshot before tightening grants; never delete documents or rewrite frozen corpus bytes.
    state_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = root / 'state' / ('team-access-before-' + uuid.uuid4().hex + '.json')
    with snapshot.open('x', encoding='utf-8') as out:
        json.dump({'state': state, 'groups': groups, 'models': models,
                   'baselines': baseline, 'workspaces': workspaces,
                   'default_permissions': default_permissions}, out, indent=2)
    plan['before'] = str(snapshot)
    permissions = copy.deepcopy(default_permissions)
    permissions['sharing'] = {k: False for k in permissions['sharing']}
    permissions['access_grants'] = {'allow_users': False, 'allow_groups': False}
    permissions['chat']['share'] = False
    client.call('/api/v1/users/default/permissions', permissions)
    actual = client.call('/api/v1/users/default/permissions')
    if any(actual['sharing'].values()) or any(actual['access_grants'].values()) or actual['chat']['share']:
        raise ValueError('Default sharing permissions readback mismatch')
    if key_changed:
        state['owner_key_sha256'] = key_fingerprint
        checkpoint()
    for team in TEAMS:
        if team not in state['groups']:
            group = client.call('/api/v1/groups/create', {'name': 'ARCADE-' + team.title(),
                'description': 'ARCADE synthetic local lab ' + team,
                'permissions': team_permissions()})
            state['groups'][team] = group['id']
            checkpoint()
        else:
            group = next(g for g in groups if g['id'] == state['groups'][team])
            client.call('/api/v1/groups/id/' + group['id'] + '/update', {
                'name': group['name'], 'description': group.get('description', ''),
                'data': group.get('data'), 'permissions': team_permissions()})
    reads = [{'principal_type': 'group', 'principal_id': gid, 'permission': 'read'} for gid in state['groups'].values()]
    for model in (chat_model,):
        for scenario in 'UWMB':
            ident = model_id(scenario, model)
            if ident not in state['models']:
                client.call('/api/v1/models/create', {'id': ident, 'base_model_id': None,
                    'name': 'ARCADE ' + scenario + ' / ' + model,
                    'meta': {'description': 'Synthetic single-turn RAG experiment; attach a permitted Knowledge collection',
                             'capabilities': {'file_context': True, 'vision': False, 'citations': True}},
                    'params': {'function_calling': 'default'}, 'access_grants': reads, 'is_active': True})
                state['models'][ident] = ident
                checkpoint()
            else:
                current = next(m for m in models if m['id'] == ident)
                desired = clean_grants(reads)
                if desired != clean_grants(current['access_grants']):
                    client.call('/api/v1/models/model/access/update', {'id': ident, 'access_grants': desired})
    actual_models = client.call('/api/v1/models/all')
    for model in (chat_model,):
        for scenario in 'UWMB':
            matches = [m for m in actual_models if m['id'] == model_id(scenario, model)]
            if len(matches) != 1 or clean_grants(matches[0]['access_grants']) != clean_grants(reads):
                raise ValueError('Model access readback mismatch')
    for kind, kb in baseline.items():
        ident = kb['id']
        current = client.call('/api/v1/knowledge/' + ident)
        if clean_grants(current['access_grants']) != clean_grants(kb['access_grants']):
            raise ValueError('Baseline access changed concurrently; rerun dry-run')
        desired = clean_grants(team_grants(state['groups']['harness']))
        client.call('/api/v1/knowledge/' + ident + '/access/update', {'access_grants': desired})
        if clean_grants(client.call('/api/v1/knowledge/' + ident)['access_grants']) != desired:
            raise ValueError('Baseline grant readback mismatch')
    for team in TEAMS:
        desired = clean_grants(team_grants(state['groups'][team], True))
        if team not in state['workspaces']:
            workspace = client.call('/api/v1/knowledge/create', {
                'name': 'ARCADE ' + team.title() + ' Workspace',
                'description': 'Private team drafts; submit evidence explicitly to Harness.',
                'access_grants': desired})
            state['workspaces'][team] = workspace['id']
            checkpoint()
        ident = state['workspaces'][team]
        current = client.call('/api/v1/knowledge/' + ident)
        if team in workspaces and clean_grants(current['access_grants']) != clean_grants(workspaces[team]['access_grants']):
            raise ValueError('Workspace access changed concurrently; rerun dry-run')
        client.call('/api/v1/knowledge/' + ident + '/access/update', {'access_grants': desired})
        if clean_grants(client.call('/api/v1/knowledge/' + ident)['access_grants']) != desired:
            raise ValueError('Workspace grant readback mismatch')
    state['schema'] = 'arcade-team-access/2'
    checkpoint()
    memberships = {team: set(client.call('/api/v1/groups/id/' + gid + '/export')['user_ids'])
                   for team, gid in state['groups'].items()}
    check_memberships(memberships)
    for team, uid in resolved:
        if any(uid in values for other, values in memberships.items() if other != team):
            raise ValueError('User already belongs to another ARCADE team; no membership was removed')
        if uid not in memberships[team]:
            client.call('/api/v1/groups/id/' + state['groups'][team] + '/users/add', {'user_ids': [uid]})
    memberships = {team: set(client.call('/api/v1/groups/id/' + gid + '/export')['user_ids'])
                   for team, gid in state['groups'].items()}
    check_memberships(memberships)
    if any(uid not in memberships[team] for team, uid in resolved):
        raise ValueError('Membership readback mismatch')
    previews = {team: client.call('/api/v1/groups/id/' + gid + '/preview') for team, gid in state['groups'].items()}
    actual_groups = client.call('/api/v1/groups/')
    for gid in state['groups'].values():
        found = [g for g in actual_groups if g['id'] == gid]
        if len(found) != 1:
            raise ValueError('Group readback mismatch')
        p = found[0]['permissions']
        if any(p.get('sharing', {}).values()) or any(p.get('access_grants', {}).values()) or p.get('chat', {}).get('share'):
            raise ValueError('Group sharing permissions readback mismatch')
    # Previews and all identity mapping remain local, never in member evidence bundles.
    audit = root / 'state' / ('team-access-audit-' + uuid.uuid4().hex + '.json')
    with audit.open('x', encoding='utf-8') as out:
        json.dump(previews, out, indent=2)
    plan['audit'] = str(audit)
    return plan


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--corpus', required=True)
    p.add_argument('--members')
    p.add_argument('--chat-model', help='Select an existing pinned chat model on a legacy operator only')
    p.add_argument('--group-map', help='Local JSON with exact IDs of three empty, owner-created team groups; first run only')
    p.add_argument('--apply', action='store_true')
    p.add_argument('--owner-start', action='store_true')
    p.add_argument('--rebind-key', action='store_true', help='Explicitly review/rebind local state after administrator API-key rotation')
    a = p.parse_args()
    if a.apply and not a.owner_start:
        raise ValueError('--apply requires --owner-start; empty KB creation may call embeddings')
    if a.rebind_key and not a.owner_start:
        raise ValueError('--rebind-key requires --owner-start')
    rows = roster(a.members)
    token = getpass.getpass('Local administrator API key (hidden): ')
    group_map = json.loads(Path(a.group_map).read_text('utf-8')) if a.group_map else None
    print(json.dumps(provision(Client(token), a.corpus, rows, a.apply, rebind_key=a.rebind_key, group_map=group_map, chat_model=a.chat_model), indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Setup stopped: ' + (str(exc) if type(exc) is ValueError else type(exc).__name__))
        raise SystemExit(1)
