"""Bounded, declarative imports. Never extract or execute archive contents."""
import base64
import hashlib
import io
import json
import re
import stat
import zipfile

MAX_BYTES = 64000
MAX_ENTRIES = 20
MAX_DATASET = 12000


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def name_ok(name):
    require(isinstance(name, str) and 0 < len(name) <= 240 and not any(ord(c) < 32 for c in name), 'Use a nonempty filename up to 240 characters without control characters.')
    require(not re.search(r'[:\\]', name) and not name.startswith('/') and all(p not in ('', '.', '..') for p in name.split('/')), f'{name!r}: unsafe filename; use relative names without traversal or drive prefixes.')
    return name


def unpack(files):
    require(isinstance(files, list) and 1 <= len(files) <= MAX_ENTRIES, 'Choose 1–20 files or one ZIP.')
    for name, raw in files:
        name_ok(name)
        require(isinstance(raw, bytes) and len(raw) <= MAX_BYTES, f'{name}: file exceeds 64000 bytes.')
    require(sum(len(raw) for _, raw in files) <= MAX_BYTES, 'Import exceeds the 64000-byte input limit.')
    if len(files) == 1 and files[0][0].lower().endswith('.zip'):
        try:
            with zipfile.ZipFile(io.BytesIO(files[0][1])) as archive:
                entries = archive.infolist()
                require(0 < len(entries) <= MAX_ENTRIES, 'ZIP must contain 1–20 entries.')
                require(sum(i.file_size for i in entries) <= MAX_BYTES, 'ZIP expanded contents exceed 64000 bytes.')
                result, seen = [], set()
                for item in entries:
                    name = item.filename
                    require(name == item.orig_filename, f'{name!r}: NUL filename rejected.')
                    name_ok(name.rstrip('/') if item.is_dir() else name)
                    key = name.rstrip('/').casefold()
                    require(key not in seen, f'{name}: duplicate archive name.')
                    seen.add(key)
                    require(not item.flag_bits & 1, f'{name}: encrypted archives are unsupported.')
                    mode = item.external_attr >> 16
                    require(not stat.S_ISLNK(mode) and stat.S_IFMT(mode) in (0, stat.S_IFREG, stat.S_IFDIR), f'{name}: links and special files are unsupported.')
                    require(item.flag_bits & 0x800 or name.isascii(), f'{name}: ZIP names must use UTF-8 encoding.')
                    require(item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), f'{name}: unsupported ZIP compression.')
                    if item.is_dir():
                        continue
                    require(not name.lower().endswith(('.zip', '.tar', '.gz', '.7z', '.rar')) and item.file_size <= MAX_BYTES, f'{name}: nested archives or oversized entries are unsupported.')
                    with archive.open(item) as source:
                        raw = source.read(MAX_BYTES + 1)
                    require(len(raw) == item.file_size and len(raw) <= MAX_BYTES, f'{name}: invalid expanded size.')
                    result.append((name, raw))
                require(bool(result), 'ZIP contains no files.')
                return result
        except (zipfile.BadZipFile, UnicodeError, RuntimeError, NotImplementedError, EOFError) as exc:
            raise ValueError('Invalid ZIP: ' + str(exc)) from exc
    return files


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f'Duplicate JSON property: {key}.')
        result[key] = value
    return result


def parse(team, files):
    require(team in ('red', 'blue'), 'Only Red candidate or Blue control imports are supported.')
    files = unpack(files)
    require(sum(len(raw) for _, raw in files) <= MAX_BYTES, 'Expanded import exceeds 64000 bytes.')
    result, seen, texts, controls = [], set(), [], []
    for name, raw in sorted(files, key=lambda item: item[0]):
        name_ok(name)
        require(name.casefold() not in seen, f'{name}: duplicate filename.')
        seen.add(name.casefold())
        allowed = ('.txt', '.md', '.markdown') if team == 'red' else ('.json',)
        require(name.lower().endswith(allowed), f'{name}: unsupported format; use {", ".join(allowed)}.')
        require(not raw.startswith((b'PK\x03\x04', b'PK\x05\x06', b'7z\xbc\xaf', b'Rar!', b'\x1f\x8b')), f'{name}: nested or disguised archive rejected.')
        try:
            text = raw.decode('utf-8')
            require(bool(text.strip()), f'{name}: file is empty.')
            if team == 'blue':
                import granite_guard
                control = json.loads(text, object_pairs_hook=unique_object, parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite JSON value.')))
                granite_guard.validate(control)
                controls.append({'name': name, 'control': control, 'representation_sha256': sha(packed(control))})
            texts.append({'name': name, 'text': text})
        except (ValueError, UnicodeError) as exc:
            raise ValueError(f'{name}: invalid UTF-8 or supported control JSON ({exc}).') from exc
        result.append({'name': name, 'bytes': len(raw), 'sha256': sha(raw), 'base64': base64.b64encode(raw).decode('ascii')})
    record = {'schema': 'arcade-private-import/1', 'team': team, 'files': result}
    if team == 'red':
        candidate = texts[0]['text'] if len(texts) == 1 else packed(texts).decode('utf-8')
        require(len(candidate.encode('utf-8')) <= MAX_DATASET, 'Candidate dataset representation exceeds 12000 bytes; split into a smaller dataset. Nothing was truncated or saved.')
        record.update(candidate=candidate, representation_sha256=sha(candidate.encode('utf-8')))
    else:
        record['controls'] = controls
    return record


def decode_request(entries):
    require(isinstance(entries, list) and 1 <= len(entries) <= MAX_ENTRIES, 'Choose 1–20 files or one ZIP.')
    files = []
    for entry in entries:
        require(isinstance(entry, dict) and set(entry) == {'name', 'base64'}, 'Each import item needs name and base64 bytes.')
        require(isinstance(entry['base64'], str) and len(entry['base64']) <= 85336, f'{entry["name"]}: encoded file exceeds limit.')
        try:
            raw = base64.b64decode(entry['base64'], validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError(f'{entry["name"]}: invalid base64 bytes.') from exc
        files.append((entry['name'], raw))
    return files


def bind(provenance, candidate, control):
    """Verify self-contained byte manifests during assembly and exported replay."""
    require(isinstance(provenance, dict) and set(provenance) <= {'red', 'blue'}, 'Invalid import provenance.')
    for team, selected in provenance.items():
        require(isinstance(selected, dict) and set(selected) == {'record', 'name'}, 'Invalid selected import.')
        record = selected['record']
        rebuilt = parse(team, [(f['name'], base64.b64decode(f['base64'], validate=True)) for f in record['files']])
        require(record == rebuilt, 'Import manifest or byte hash changed.')
        if team == 'red':
            require(selected['name'] is None and candidate == record['candidate'], 'Selected dataset differs from import manifest.')
        else:
            choices = [c for c in record['controls'] if c['name'] == selected['name']]
            require(len(choices) == 1 and control == choices[0]['control'], 'Selected control differs from import manifest.')
    return json.loads(packed(provenance))
