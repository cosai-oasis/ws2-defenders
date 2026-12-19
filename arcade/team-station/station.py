"""Shared desktop station lifecycle. No shell, inference, deletion or pin replacement."""
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import signal

from setup_assistant import docker_path


def exclusive_json(path, value):
    with Path(path).open('x', encoding='utf-8') as out:
        json.dump(value, out, indent=2)


class Station:
    project = 'arcade-desktop'
    owner = project + '-station-owner'

    def __init__(self, root, docker=None):
        import platform
        self.root = Path(root).absolute()
        if any(p.is_symlink() or p.is_junction() for p in (self.root, *self.root.parents)):
            raise ValueError('Use an extracted local station folder, not a linked folder')
        self.config = str(self.root / ('compose.vm.yaml' if (self.root/'vm-profile.json').is_file() else 'compose.yaml'))
        self.docker = docker or docker_path(platform.system())
        if not self.docker:
            raise ValueError('Install/start Docker Engine with Compose on Linux, or Docker Desktop on Windows/Mac, then check again')

    def command(self, *args, live=False, timeout=60):
        env = os.environ.copy()
        env['ARCADE_LIVE'] = '1' if live else '0'
        env['PATH'] = str(Path(self.docker).parent) + os.pathsep + env.get('PATH', '')
        options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
        process = subprocess.Popen([self.docker, *args], cwd=self.root, env=env, shell=False,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   encoding='utf-8', errors='replace', **options)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            if os.name == 'nt':
                subprocess.run([str(Path(os.environ['SystemRoot'])/'System32/taskkill.exe'), '/PID', str(process.pid), '/T', '/F'], capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=30)
            raise ValueError('Docker client timed out and was stopped. Docker may still be changing containers. Inspect Docker Desktop, then use Stop station before retrying.') from exc
        if process.returncode:
            detail = '\n'.join(stderr.splitlines()[-12:])
            secret_file = self.root / '.env'
            if secret_file.is_file():
                for line in secret_file.read_text(encoding='utf-8').splitlines():
                    if '=' in line and line.split('=', 1)[1]: detail = detail.replace(line.split('=', 1)[1], '[redacted]')
            raise ValueError('Docker operation failed. Check Docker Desktop:\n' + detail)
        return stdout.strip()

    def ownership(self, action):
        if action not in ('Start', 'Stop', 'Preflight'):
            raise ValueError('Unknown station action')
        volumes = self.command('volume', 'ls', '-q', '--filter', 'name=' + self.project).splitlines()
        rows = self.command('ps', '-a', '--no-trunc', '--filter', 'label=com.docker.compose.project=' + self.project,
                            '--format', '{{.ID}} {{.State}}').splitlines()
        ids, services, running = [], {}, {}
        for row in rows:
            identity, status = row.split(' ', 1)
            labels = json.loads(self.command('inspect', '--format', '{{json .Config.Labels}}', identity))
            expected = {'com.docker.compose.project': self.project, 'com.docker.compose.project.working_dir': str(self.root),
                        'com.docker.compose.project.config_files': self.config}
            if not isinstance(labels, dict) or any(labels.get(k) != v for k, v in expected.items()):
                raise ValueError('This engine has a foreign or unverified station. Use its original folder')
            ids.append(identity)
            service = labels.get('com.docker.compose.service')
            services[service] = identity
            if status == 'running' and str(labels.get('com.docker.compose.oneoff', '')).lower() != 'true':
                if action == 'Preflight' and service in running:
                    raise ValueError('Multiple running containers for one station service')
                running[service] = identity
        has_data = self.project + '_openwebui-data' in volumes
        has_owner = self.owner in volumes
        reserve = action == 'Start' or (action == 'Stop' and bool(ids))
        if not has_owner:
            if has_data and not services.get('openwebui'):
                raise ValueError('Historical WebUI data has no container proving its owner; preserve it')
            if reserve:
                self.command('volume', 'create', '--label', 'org.arcade.working_dir=' + str(self.root),
                             '--label', 'org.arcade.config_file=' + self.config, self.owner)
        if reserve or has_owner:
            claim = json.loads(self.command('volume', 'inspect', '--format', '{{json .Labels}}', self.owner))
            if not isinstance(claim, dict) or claim.get('org.arcade.working_dir') != str(self.root) or claim.get('org.arcade.config_file') != self.config:
                raise ValueError('This Docker engine is reserved for another station folder')
        if action == 'Start' and (ids or has_data) and not (self.root / '.env').is_file():
            raise ValueError('Restore the original .env before starting this existing station')
        if action == 'Preflight' and not all(running.get(s) for s in ('evidence', 'openwebui')):
            raise ValueError('Start both station services in SAFE mode before preflight')
        return {'docker': self.docker, 'ids': ids, 'evidence': running.get('evidence')}

    def initialize(self, chat=None, embedding=None, context=None):
        from check_environment import host_metadata, validate_metadata
        path = self.root / 'model-pins.json'
        if path.exists():
            pins = json.loads(path.read_text(encoding='utf-8'))
            for value, key in ((chat, 'chat_model'), (embedding, 'embedding_model'), (context, 'context_length')):
                if value is not None and str(value) != str(pins.get(key)):
                    raise ValueError('Requested value differs from the frozen profile; do not overwrite pins')
        else:
            if not chat or not embedding or type(context) is not int or not 1024 < context <= 2147483647:
                raise ValueError('Select installed chat/embedding models and a whole context value greater than 1024')
            data = host_metadata()
            models = {}
            for name in (chat, embedding):
                matches = [m for m in data['tags']['models'] if m.get('name') == name]
                if any(m.get('remote_model') or m.get('remote_host') for m in matches):
                    raise ValueError('Choose a local model, not a remote Ollama model')
                if len(matches) != 1 or not re.fullmatch('[0-9a-fA-F]{64}', matches[0].get('digest', '')):
                    raise ValueError('Select an installed model with an exact manifest digest')
                models[name] = matches[0]['digest']
            pins = {'ollama_version': data['version']['version'], 'models': models, 'chat_model': chat,
                    'embedding_model': embedding, 'context_length': context}
        if (type(pins.get('context_length')) is not int or not 1024 < pins['context_length'] <= 2147483647
                or not all(pins.get('models', {}).get(pins.get(k)) for k in ('chat_model', 'embedding_model'))):
            raise ValueError('Invalid frozen model profile')
        validate_metadata(host_metadata(), pins)
        self.ownership('Start')
        if not (self.root / '.env').exists():
            fd = os.open(self.root / '.env', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8', newline='') as out:
                out.write('ARCADE_GATEWAY_TOKEN=' + secrets.token_hex(32) + '\nWEBUI_SECRET_KEY=' + secrets.token_hex(32) + '\n')
        if not path.exists():
            exclusive_json(path, pins)
        for name in ('evidence', 'diagnostics', 'state', 'backups'):
            (self.root / name).mkdir(exist_ok=True)
        return pins

    def start(self, live=False, confirmation=''):
        if live and confirmation != 'START LIVE':
            raise ValueError('Owner must type START LIVE')
        self.initialize()
        self.command('compose', '-p', self.project, '-f', self.config, 'config', '--quiet', live=live)
        self.command('compose', '-p', self.project, '-f', self.config, 'up', '-d', '--force-recreate', '--pull', 'missing', live=live, timeout=3600)
        return 'LIVE station started' if live else 'SAFE station started; model calls blocked'

    def stop(self):
        ids = self.ownership('Stop')['ids']
        if not ids:
            return 'No station containers to stop'
        self.command('stop', *ids, timeout=120)
        if not (self.root / '.env').is_file():
            raise ValueError('Containers stopped. Restore original .env before SAFE reset')
        self.command('compose', '-p', self.project, '-f', self.config, 'up', '-d', '--force-recreate', 'evidence', timeout=300)
        self.command('compose', '-p', self.project, '-f', self.config, 'stop', timeout=300)
        return 'Stopped; accounts, documents and evidence retained'
