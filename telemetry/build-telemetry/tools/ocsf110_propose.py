#!/usr/bin/env python3
"""OCSF 1.10.0 pass, one-shot (kept as record): propose the re-mapping the pin bump calls for.

Writes data/candidates/2026-12-05-ocsf-1.10.yaml (issue 194):
  Q:<ask id>:ocsf110            type ask      an ask released, narrowed, reworded or new
  M:<field>:ocsf:ocsf110        type mapping  how OCSF 1.10.0 carries a field

The records are those documented in tools/xm_propose.py. Each judgement was made by
reading ocsf-schema v1.10.0 (2d20903) against the field's capture text, and its
reason quotes the schema. What 1.10.0 changed: the ai_status and ai_capability
objects on the ai_operation profile (ocsf-schema#1704, #1729), and scopes, audience
and expiration_time on delegation (#1705).

An ask proposal starts from the ask in data/mapping.yaml and a mapping proposal
replaces the field's whole OCSF entry, so this ran against mapping.yaml as it stood
before the batch was applied. It refuses to overwrite the batch once written.
"""
import copy
import os
import sys

import curate
import rules
from yamlio import dump, load

OUT = os.path.join(rules.DATA, 'candidates', '2026-12-05-ocsf-1.10.yaml')
if os.path.exists(OUT):
    sys.exit(f'{os.path.basename(OUT)} exists; this pass is a record and is not rerun over a written batch')

m = load(os.path.join(rules.DATA, 'mapping.yaml'))
asks = {a['id']: a for a in m['asks']}
SRC = 'issue-194'
out = []

def ask(aid, reason, new=False, **changes):
    p = {} if new else copy.deepcopy(asks[aid])
    p.update(changes)
    p = {k: p[k] for k in ('id', 'publication', 'summary', 'proposes', 'tracking', 'status', 'rationale') if k in p and p[k] is not None}
    out.append({'id': f'Q:{aid}:ocsf110', 'type': 'ask', 'subject': {'ask': aid}, 'source': SRC,
                'proposal': p, 'reason': reason, 'status': 'proposed'})

def field(fid, reason, coverage, constructs, gap=None, asks_=None, note=None):
    p = {'coverage': coverage, 'constructs': constructs}
    if gap: p['gap'] = gap
    if asks_: p['asks'] = asks_
    if note: p['note'] = note
    out.append({'id': f'M:{fid}:ocsf:ocsf110', 'type': 'mapping', 'subject': {'field': fid, 'publication': 'ocsf'},
                'source': SRC, 'proposal': p, 'reason': reason, 'status': 'proposed'})

V = 'Checked against ocsf-schema v1.10.0 (2d20903). '

# ---------------------------------------------------------------- asks
ask('ocsf_stop_reason', V + 'ocsf-schema#1704 merged 2026-10-13 and is in 1.10.0: objects/ai_status.json, on the ai_operation profile. The enum gained Sub-Agent Stop.',
    summary='The ai_status object on the ai_operation profile, released in 1.10.0. Its stop_reason_id carries End of Turn, Token Limit, Tool Use, Session Stop, Content Filter and Sub-Agent Stop.',
    status='released')
ask('ocsf_refusal', V + 'stop_reason_id value 5, Content Filter, is "stopped by a safety, policy, or content moderation mechanism rather than by the model"; it includes a refusal raised by a safety classifier. The set has no value for a refusal the model itself makes, and ai_status has no reason attribute. LLM Refusal is MUST, so the remaining gap needs an ask.',
    new=True, id='ocsf_refusal', publication='ocsf',
    summary="Add a refusal outcome to ai_status: a value for a refusal the model itself makes, distinct from Content Filter, and the reason given.",
    proposes=[], tracking=[], status='proposed')
ask('ocsf_ai_tool', V + 'ocsf-schema#1729 merged 2026-10-07 and is in 1.10.0: objects/ai_capability.json, on the ai_operation profile. What the ask wanted beyond the pull request moves to ocsf_ai_capability_extensions.',
    summary='The ai_capability object on the ai_operation profile, released in 1.10.0: name, kind (type_id), source, serving system and transport, the transaction_uid join key, and fingerprints of the description and schemas with an approved baseline.',
    proposes=['object:ai_capability', 'attribute:desc_fingerprint', 'attribute:baseline_fingerprint'], status='released')
ask('ocsf_ai_capability_extensions', V + 'ai_capability.type_id is Tool, Resource, Prompt Template; source_id is MCP, Function, Built-in; transport_id is stdio, Streamable HTTP, HTTP+SSE. No attribute states the authority a capability requires: is_readonly, is_destructive, is_idempotent and is_open_world are self-declared hints. This is the part of ocsf_ai_tool that 1.10.0 did not deliver.',
    new=True, id='ocsf_ai_capability_extensions', publication='ocsf',
    summary='Extend ai_capability: add the client-side MCP primitives (sampling, elicitation, roots) to type_id, add a trust-boundary value set that names direct-storage and code-execution tools, and add a required-scope attribute.',
    proposes=['attribute:tool_trust_boundary'], tracking=[], status='proposed')
ask('ocsf_delegation_lineage', V + 'ocsf-schema#1705 (merged 2026-10-21) added scopes, audience and expiration_time to delegation, so the summary drops scope and the rationale no longer says the schema has no place for audience, scopes and lifetime. #1739 and #1756 are open.',
    summary='Extend delegation with constraints (purpose, rate, locality, classification), the narrowing check and its rules, and lifecycle state; require parent_uid where a parent exists; add a root or subtree identifier. Scopes, audience and expiry arrived in 1.10.0.',
    rationale='ocsf-schema#1756 proposes the constraints as a `constraint` object.')
ask('ocsf_chain_end', V + 'digital_signature.value is in 1.10.0 (ocsf-schema#1709), so "merged after 1.9.0" is out of date. Wording only.',
    summary='Add an end-of-chain marker to attestation, so a verifier can tell a closed chain from a truncated one. The signature bytes on digital_signature (`value`, in 1.10.0) complete the signed chain head.')

# ---------------------------------------------------------------- ai_status
field('stop_reason', V + 'Each value the field names has a stop_reason_id value; "session stop (caller canceled or disconnected)" is value 4.',
      'covered', ['object:ai_status', 'attribute:stop_reason_id'], asks_=['ocsf_stop_reason'],
      note='`ai_status.stop_reason_id`. A caller cancel or disconnect is Session Stop.')
field('llm_refusal', V + 'Content Filter covers a classifier or guardrail stop. No value for a refusal the model makes and no reason attribute.',
      'partial', ['object:ai_status', 'attribute:stop_reason_id'],
      gap='Content Filter records a stop by a safety classifier or guardrail; no value for a refusal the model itself makes, and no reason',
      asks_=['ocsf_refusal'])

# ---------------------------------------------------------------- ai_capability
T = ['ocsf_ai_tool']
X = ['ocsf_ai_capability_extensions']
field('tool_name', V + 'ai_capability.name is required: "the name of the capability as advertised by its provider".',
      'covered', ['object:ai_capability', 'attribute:name'], asks_=T)
field('tool_id', V + 'ai_capability.uid: "the stable identifier of the capability itself ... a registry or catalog identifier, or a producer-derived stable key (e.g., serving server identity plus capability name)".',
      'covered', ['object:ai_capability', 'attribute:uid'], asks_=T)
field('tool_execution_id', V + 'ai_capability.transaction_uid: "correlates a request with its result across events - for MCP, the JSON-RPC request id of the call".',
      'covered', ['object:ai_capability', 'attribute:transaction_uid'], asks_=T,
      note='`task_uid` carries the handle of a long-running invocation.')
field('tool_definition_digest', V + 'desc_fingerprint, input_schema_fingerprint and output_schema_fingerprint identify the contract presented; baseline_fingerprint is the approved value. A judgement call: the schema carries one baseline against three presented fingerprints and no verdict. Proposed as covered because the field asks for the digest and a comparison the consumer can make.',
      'covered', ['object:ai_capability', 'attribute:desc_fingerprint', 'attribute:input_schema_fingerprint', 'attribute:output_schema_fingerprint', 'attribute:baseline_fingerprint'], asks_=T,
      note='The object carries the approved value in `baseline_fingerprint`, not a match verdict: the consumer compares. Which of the three presented fingerprints the baseline covers is the producer\'s to state.')
field('tool_call_io', V + 'ai_capability says per-call argument values and results "are carried by the transport objects (e.g., api.request.data / api.response.data)". API Activity inherits ai_operation from the Application category.',
      'covered', ['class:6003', 'object:ai_capability', 'object:api', 'object:request', 'object:response', 'attribute:data'], asks_=T,
      note='Arguments in `api.request.data` and results in `api.response.data`, beside `ai_capability` on the same event.')
field('tool_error_exception', V + 'With ai_capability on the event, status_id and status_detail are the outcome of that tool call, and transaction_uid joins it to the request. ai_status.permission_result_id records a call the runtime denied.',
      'covered', ['attribute:status_id', 'attribute:status_detail', 'object:ai_capability', 'attribute:permission_result_id'], asks_=T,
      note='The outcome is on the event that carries `ai_capability`; `ai_status.permission_result_id` records a call the runtime denied.')
field('mcp_server_identity_primitive', V + 'ai_capability.service is "the logical server that actually served the primitive" behind a gateway, with name and version; transport_id is the transport; dst_endpoint is the endpoint contacted; type_id is the primitive but lists only Tool, Resource and Prompt Template.',
      'partial', ['object:ai_capability', 'object:service', 'attribute:transport_id', 'attribute:type_id', 'attribute:dst_endpoint'],
      gap='type_id has Tool, Resource and Prompt Template; no value for the client-side primitives (sampling, elicitation, roots)',
      asks_=T + X,
      note='`ai_capability.service` names the server that served the primitive; behind a gateway `dst_endpoint` is the gateway.')
field('tool_type_trust_boundary', V + 'source_id (MCP, Function, Built-in) and transport_id (stdio against a networked transport, which the schema calls "a real trust boundary") carry part of the field. No value names a direct-storage or a code-execution tool.',
      'partial', ['object:ai_capability', 'attribute:source_id', 'attribute:transport_id'],
      gap='source_id and transport_id separate MCP, function and built-in tools, and local from networked servers; no value for direct-storage or code-execution',
      asks_=T + X)
field('tool_acl_required_scope', V + 'ai_capability has no attribute for the authority a capability requires or who may invoke it; its is_* attributes are self-declared hints.',
      'none', [], gap='No required-scope attribute on ai_capability', asks_=X)

# ---------------------------------------------------------------- delegation
D = ['ocsf_delegation_lineage']
field('granted_authorizations_scope', V + 'delegation.scopes: "the authorization scopes granted at this delegation node ... comparing a delegation\'s scopes with its parent\'s scopes reveals scope attenuation". The field also asks for the narrowing check and the rules it ran against.',
      'partial', ['object:delegation', 'attribute:scopes'],
      gap='Granted scopes per node; no record of the narrowing check or the rules it ran against', asks_=D)
field('resource_indicators_constraints', V + 'delegation.audience and delegation.expiration_time carry the audience and the time limit. Purpose, rate, locality and classification limits have no attribute; ocsf-schema#1756 is open.',
      'partial', ['object:delegation', 'attribute:audience', 'attribute:expiration_time'],
      gap='Audience and expiry on delegation; no purpose, rate, locality or classification limit', asks_=D)
field('token_exchange_scope_narrowing_check', V + 'The granted side is now on delegation (scopes, audience, expiration_time). The requested scope, the grant type and the check after issuance are not.',
      'partial', ['class:3002', 'object:delegation', 'attribute:scopes', 'attribute:audience'],
      gap='Granted scopes and audience on delegation; no requested scope, so no requested-versus-granted delta', asks_=D)

# ---------------------------------------------------------------- other
field('authorization_decision_record', V + 'ai_status.permission_result_id (Allowed, Denied) is "the outcome of the agent runtime\'s permission check for this operation, as reported by the runtime". It carries the decision only.',
      'partial', ['class:3003', 'object:ai_status', 'attribute:permission_result_id'],
      gap="ai_status.permission_result_id carries the runtime's allow or deny; no reason code, deciding authority, rule or obligations",
      asks_=['ocsf_ai_authorization'])
old = m['fields']['agent_registration_identity']['ocsf']
field('agent_registration_identity', V + 'The quoted description of ai_agent is unchanged in 1.10.0; the note names the pinned release. Wording only.',
      old['coverage'], old['constructs'],
      note=old['note'].replace('OCSF 1.9.0', 'OCSF 1.10.0'))

for c in out:
    if not c['proposal'].get('constructs', True):
        del c['proposal']['constructs']
dump(out, OUT, curate.HEADER)
print(f'wrote {len(out)} candidates to {os.path.basename(OUT)}')
