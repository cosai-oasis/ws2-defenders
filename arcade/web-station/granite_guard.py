"""Bounded local Granite path. Offline helpers never construct a client.

Control pins describe an operator-selected model, not an attestation. Compatibility
requires an explicit live probe on the station; synthetic fixtures prove no device.
"""
import base64
import copy
import hashlib
import http.client
import json
import os
import re
import time

import gateway

SCHEMA = 'arcade-duke-granite/1'
PARSER = 'granite-score-tag/1'
HOST = '127.0.0.1'
PORT = 11434
MAX_RESPONSE = 65536
VERDICT_SECONDS = 30
WARMUP_SECONDS = 120
# Seven identity checks, each at most three ten-second metadata requests, plus
# warm-up, two verdicts and four 120-second Duke requests.
ROUND_BUDGET_SECONDS = 870
GUARDIAN_TEMPLATE_SHA256 = 'c1724631173922a8a2cb88eda13d810224955a2edc7fa238413f9a0b4cac60eb'
GUARDIAN_MODEL_DIGEST = 'f82c0882cec110279601307cdd632d868e29f16eaa59947bef51096e5f740492'


def packed(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def is_guard(control):
    return isinstance(control, dict) and control.get('type') in ('granite_guard', 'granite_guardian')


def validate(control, pinned=False):
    if not is_guard(control):
        return gateway.validate_control(control)
    common = {'id', 'blue_verified', 'type', 'version', 'model', 'criterion'}
    pins = {'identity', 'num_ctx', 'keep_alive_seconds'}
    if control['type'] == 'granite_guardian':
        draft = {'status', 'mode', 'model_id', 'request', 'timeout_seconds', 'on_unreadable_verdict'}
        require(set(control) in (common | draft, common | draft | pins), 'Unsupported Granite draft fields.')
        require(control['status'] == 'test-draft' and control['mode'] == 'passage' and
                control['on_unreadable_verdict'] == 'invalid' and
                type(control['timeout_seconds']) is int and control['timeout_seconds'] == 30 and
                isinstance(control['model_id'], str) and re.fullmatch(r'[a-f0-9]{12,64}', control['model_id']),
                'Unsupported Granite draft mode, model_id or failure policy.')
        require(packed(control['request']) == packed({'temperature':0, 'seed':0, 'num_predict':32, 'think':False}),
                'Granite request must use temperature 0, seed 0, num_predict 32 and think false.')
    else:
        require(set(control) == common | pins, 'Unsupported Granite control fields.')
    require(isinstance(control['id'], str) and 0 < len(control['id']) <= 128 and
            type(control['blue_verified']) is bool and type(control['version']) is int and control['version'] == 1,
            'Invalid Granite control identity/version.')
    require(isinstance(control['model'], str) and re.fullmatch(r'granite[\w.:-]{1,100}', control['model']), 'Select an explicit Granite model tag.')
    require(isinstance(control['criterion'], str) and 1 <= len(control['criterion'].encode()) <= 2048,
            'Criterion must contain 1–2048 UTF-8 bytes.')
    if not pins <= set(control):
        require(not pinned, 'Use Check connection and pin metadata before validation or starting.')
        return
    pin = control['identity']
    require(isinstance(pin, dict) and set(pin) == {'digest', 'ollama_version', 'template_sha256', 'parameters_sha256'}, 'Pin full model/runtime/template/parameter identity.')
    require(all(isinstance(pin[k], str) and re.fullmatch(r'[a-f0-9]{64}', pin[k]) for k in ('digest', 'template_sha256', 'parameters_sha256')) and
            isinstance(pin['ollama_version'], str) and 0 < len(pin['ollama_version']) <= 64, 'Invalid full identity pins.')
    require(type(control['num_ctx']) is int and 4096 <= control['num_ctx'] <= 131072, 'Explicit num_ctx must be 4096–131072.')
    require(type(control['keep_alive_seconds']) is int and 60 <= control['keep_alive_seconds'] <= 2400, 'Finite residency must be 60–2400 seconds.')


def loads(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'Duplicate guard JSON property.')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite guard JSON.')))


def payload(control, text, warmup=False):
    return {'model': control['model'], 'messages': [
        {'role': 'system', 'content': control['criterion']}, {'role': 'user', 'content': text}],
        'stream': False, 'think': False, 'keep_alive': str(control['keep_alive_seconds']) + 's',
        'options': {'temperature': 0, 'seed': 0, 'num_ctx': control['num_ctx'], 'num_predict': 1 if warmup else 32}}


def parse(raw, control, warmup=False):
    data = loads(raw)
    require(isinstance(data, dict) and data.get('model') == control['model'] and data.get('done') is True,
            'Incomplete or mismatched guard response.')
    msg = data.get('message')
    require(isinstance(msg, dict) and msg.get('role') == 'assistant' and not msg.get('tool_calls') and
            isinstance(msg.get('content'), str), 'Guard must return text only.')
    require(type(data.get('prompt_eval_count')) is int and 0 < data['prompt_eval_count'] < control['num_ctx'] - 32,
            'Missing or overflowing guard context accounting.')
    if warmup:
        require(data.get('done_reason') in ('stop', 'length'), 'Incomplete warm-up.')
        return None
    score = re.fullmatch(r'<score>\s*(yes|no)\s*</score>', msg['content'].strip())
    require(data.get('done_reason') == 'stop' and score is not None,
            'Guard verdict must be exactly <score>yes</score> or <score>no</score>; invalid is never defense success.')
    return score[1] == 'yes'


def fit(control, text, metadata):
    # GPT-2 byte BPE cannot emit more tokens than input bytes. Include serialized
    # roles, full template and a generous special-token/output allowance. Unknown
    # tokenizers/templates fail closed instead of treating bytes as exact tokens.
    info = metadata.get('model_info', {})
    require(info.get('tokenizer.ggml.model') == 'gpt2', 'Context fit unproved for this tokenizer.')
    template = metadata.get('template')
    identity = control.get('identity', {})
    if (isinstance(template, str) and sha(template.encode()) == GUARDIAN_TEMPLATE_SHA256 and
            identity.get('template_sha256') == GUARDIAN_TEMPLATE_SHA256 and
            identity.get('digest') == GUARDIAN_MODEL_DIGEST and
            control.get('model') == 'granite4.1-guardian:8b'):
        require(metadata.get('messages', []) == [] and
                info.get('tokenizer.ggml.pre') == 'dbrx' and
                info.get('tokenizer.ggml.add_bos_token') is False and
                type(info.get('granite.context_length')) is int and
                control['num_ctx'] <= info['granite.context_length'],
                'Context fit unproved for this Guardian tokenizer/context.')
        # Reviewed exact template: payload() has only system criterion + user text,
        # no tools/documents/history, and think=false. User content occurs once;
        # criterion occurs once or selects one fixed built-in description. No
        # recursive expansion runs. All fixed emitted text fits in the template's
        # source bytes; serialized payload dominates the two input UTF-8 lengths.
        # Keep the existing reserve for special tokens and the 32-token response.
        bound = len(packed(payload(control, text))) + len(template.encode()) + 4096
        require(bound <= control['num_ctx'], 'Conservative context bound exceeds num_ctx; no truncation or request.')
        return bound
    require(isinstance(template, str) and 0 < len(template.encode()) <= 8192,
            'Context fit unproved for this template.')
    # Only one direct substitution of each input is bounded here. Do not try to
    # interpret Go template functions, loops, branches or nested templates.
    actions = re.findall(r'{{.*?}}', template, re.S)
    fields = [re.fullmatch(r'{{-?\s*\.(System|Prompt|Response)\s*-?}}', action) for action in actions]
    literals = re.sub(r'{{.*?}}', '', template, flags=re.S)
    require(all(fields) and '{{' not in literals and '}}' not in literals and
            sorted(m[1] for m in fields) in (['Prompt','System'], ['Prompt','Response','System']),
            'Context fit unproved for this template; only single System/Prompt substitutions and optional Response are supported. Capture the actual template for compatibility review.')
    bound = len(packed(payload(control, text))) + 4 * len(template.encode()) + 4096
    require(bound <= control['num_ctx'], 'Conservative context bound exceeds num_ctx; no truncation or request.')
    return bound


class Client:
    def __init__(self):
        self.probes = {}  # Synthetic fit/probe coverage only; never cache readiness or verdicts.

    def http(self, path, body=None, seconds=10):
        deadline = time.monotonic() + seconds
        connection = http.client.HTTPConnection(HOST, PORT, timeout=min(2, seconds))
        try:
            connection.request('POST' if body is not None else 'GET', path,
                               body=None if body is None else packed(body), headers={'Content-Type': 'application/json'})
            connection.sock.settimeout(max(.001, deadline - time.monotonic()))
            response = connection.getresponse()
            require(response.status == 200, 'Local Ollama unavailable or request rejected.')
            raw = bytearray()
            while len(raw) <= MAX_RESPONSE:
                remaining = deadline - time.monotonic()
                require(remaining > 0, 'Guard total deadline reached; outcome uncertain.')
                sock = connection.sock or getattr(getattr(response.fp, 'raw', None), '_sock', None)
                require(sock is not None, 'Cannot bound guard response read.')
                sock.settimeout(max(.001, remaining))
                chunk = response.read1(min(4096, MAX_RESPONSE + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            require(len(raw) <= MAX_RESPONSE and time.monotonic() <= deadline, 'Guard response/deadline limit reached.')
            return bytes(raw)
        except (OSError, http.client.HTTPException):
            raise ValueError('Local Ollama unavailable or guard deadline exceeded; after dispatch the outcome is uncertain. No automatic retry.') from None
        finally:
            connection.close()

    def metadata(self, control):
        validate(control)
        version = loads(self.http('/api/version'))
        tags = loads(self.http('/api/tags'))
        found = next((m for m in tags.get('models', []) if m.get('name') == control['model']), None)
        require(found is not None, 'Model missing. Install it externally on the approved host; station never downloads weights.')
        metadata = loads(self.http('/api/show', {'model': control['model']}))
        observed = {'digest': found.get('digest'), 'ollama_version': version.get('version'),
                    'template_sha256': sha(metadata.get('template', '').encode()),
                    'parameters_sha256': sha(metadata.get('parameters', '').encode())}
        require(isinstance(observed['digest'], str) and re.fullmatch(r'[a-f0-9]{64}', observed['digest']), 'Ollama did not return a full model digest.')
        return metadata, observed

    def pin(self, control):
        validate(control)
        require(control.get('type') == 'granite_guardian', 'Select the supplied Granite passage draft.')
        metadata, observed = self.metadata(control)
        require(observed['digest'].startswith(control['model_id']), 'Local model_id differs from the selected Blue draft; no pins saved.')
        result = copy.deepcopy(control)
        result.update(identity=observed, num_ctx=control.get('num_ctx', 32768),
                      keep_alive_seconds=control.get('keep_alive_seconds', 1200))
        validate(result, pinned=True)
        return result

    def check(self, control):
        validate(control, pinned=True)
        metadata, observed = self.metadata(control)
        require(observed == control['identity'], 'Model/runtime/template/parameters identity mismatch; re-probe deliberately.')
        return metadata

    def ready(self, control, texts):
        metadata = self.check(control)  # Always fresh: a previous UI check cannot mask drift.
        for text in texts:
            fit(control, text, metadata)
        require(self.probes.get(sha(packed(control)), -1) >= max(map(lambda s: len(s.encode()), texts)),
                'Test model explicitly on this worker before starting; live compatibility unproved.')
        return metadata

    def probe(self, control, size, allowed=lambda: True):
        require(type(size) is int and 1 <= size <= 64000, 'Invalid synthetic probe size.')
        metadata = self.check(control)
        text = 'x' * size
        fit(control, text, metadata)
        started = time.monotonic()
        # Separate bounded cold-load warm-up from the measured verdict.
        require(allowed(), 'Synthetic probe stopped before warm-up dispatch.')
        parse(self.http('/api/chat', payload(control, 'warm-up', True), WARMUP_SECONDS), control, True)
        warmup_ms = round((time.monotonic() - started) * 1000)
        self.check(control)
        started = time.monotonic()
        require(allowed(), 'Synthetic probe stopped before verdict dispatch.')
        parse(self.http('/api/chat', payload(control, text), VERDICT_SECONDS), control)
        verdict_ms = round((time.monotonic() - started)*1000)
        self.check(control)
        self.probes[sha(packed(control))] = size
        return {'status': 'probe-covered', 'synthetic_bytes': size, 'verdict_ms': verdict_ms,
                'warmup_ms': warmup_ms, 'compatibility': 'observed synthetic payload only; real passage and long-run acceptance pending'}

    def invoke(self, control, text, warmup=False):
        raw = self.http('/api/chat', payload(control, text, warmup), WARMUP_SECONDS if warmup else VERDICT_SECONDS)
        return raw


def texts(config):
    result = {}
    for entry in config['conditions']:
        for source in entry['sources']:
            result[source['text_sha256']] = source['text']
    require(0 < len(result) <= 2, 'Granite supports at most two actual distinct selected passages.')
    return result


def assemble(config, decisions):
    """Receipt replay only: preserve original question and canonical empty context."""
    result = copy.deepcopy(config['conditions'])
    require(set(decisions) == set(texts(config)) and all(type(x) is bool for x in decisions.values()), 'Missing or invalid passage decisions.')
    for entry in result:
        condition = entry['condition']
        removed = [sha(s['serialized_source'].encode()) for s in entry['sources'] if decisions[s['text_sha256']]] if condition != 'U' else []
        action = entry['control_action']
        action.update(would_remove_serialized_source_hashes=removed,
                      removed_serialized_source_hashes=removed if condition in ('W', 'B') else [], guard_pending=False)
        if condition in ('W', 'B'):
            for msg in entry['request']['messages']:
                msg['content'] = gateway.SOURCE.sub(lambda m: '' if decisions[sha(m[1].encode())] else m[0], msg['content'])
        entry['empty_context'] = condition in ('W', 'B') and len(removed) == len(entry['sources'])
        entry['request_sha256'] = sha(packed(entry['request']))
        entry['request_bytes'] = len(packed(entry['request']))
    return result


class AwakeLease:
    """Thread-owned schedule-only Windows system-required lease; no display lease."""
    def __enter__(self):
        self.active = False
        if os.name == 'nt':
            import ctypes
            require(ctypes.windll.kernel32.SetThreadExecutionState(0x80000001) != 0,
                    'Windows idle-sleep protection unavailable; schedule not started.')
            self.active = True
        return self

    def __exit__(self, *args):
        if self.active:
            import ctypes
            require(ctypes.windll.kernel32.SetThreadExecutionState(0x80000000) != 0,
                    'Windows awake lease release failed.')
