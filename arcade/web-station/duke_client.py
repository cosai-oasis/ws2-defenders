"""List your Duke model IDs; --model ID makes one benign connectivity check."""
import argparse
import getpass
import http.client
import json
import sys
import warnings
import socket
import ssl
from urllib import error, request

BASE = "https://litellm.oit.duke.edu/v1"


class CheckError(Exception):
    pass


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # Never forward a bearer token to a redirected destination.


class _ProbeConnection(http.client.HTTPSConnection):
    """Observe one connection without changing the TLS implementation or socket defaults."""

    def __init__(self, *args, metrics, **kwargs):
        super().__init__(*args, **kwargs)
        self.metrics = metrics
        # HTTPConnection stores its socket factory on each instance.
        create = self._create_connection

        def open_socket(*args, **kwargs):
            metrics['phase'] = 'connect'
            try:
                sock = create(*args, **kwargs)
            except socket.gaierror:
                metrics['phase'] = 'dns'
                raise
            metrics['phase'] = 'tls'
            return sock

        self._create_connection = open_socket

    def connect(self):
        super().connect()
        self.metrics['phase'] = 'http'


class _ProbeHandler(request.HTTPSHandler):
    def __init__(self, metrics, context):
        super().__init__(context=context)
        self.metrics = metrics

    def https_open(self, req):
        return self.do_open(_ProbeConnection, req, metrics=self.metrics, context=self._context)


def opener(*, probe_metrics=None):
    handlers = [request.ProxyHandler({}), NoRedirect()]
    context = None
    if sys.platform == 'darwin' and getattr(sys, 'frozen', False):
        # Frozen Python does not inherit the developer machine's CA files.
        # Use macOS Security trust for Duke only, leaving localhost TLS intact.
        import truststore
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if probe_metrics is not None:
        handlers.append(_ProbeHandler(probe_metrics, context))
    elif context is not None:
        handlers.append(request.HTTPSHandler(context=context))
    return request.build_opener(*handlers)


def connection_error(exc, probing=False):
    cause = exc.reason if isinstance(exc, error.URLError) else exc
    if isinstance(cause, ssl.SSLCertVerificationError):
        message = 'Duke TLS certificate could not be verified. Check the device clock and trusted certificates; do not disable certificate checks.'
    elif isinstance(cause, ssl.SSLError):
        message = 'Duke TLS handshake failed. Contact Duke OIT; keep certificate verification enabled.'
    elif isinstance(cause, ConnectionRefusedError):
        message = 'Duke Gateway refused the TCP connection. Contact Duke OIT about endpoint availability.'
    elif isinstance(cause, ConnectionResetError):
        message = 'The connection to Duke Gateway was reset. A network filter or service interruption may be involved.'
    elif isinstance(cause, socket.gaierror):
        message = 'Duke hostname could not be resolved. Check your internet connection and DNS settings.'
    elif isinstance(cause, (TimeoutError, socket.timeout)):
        message = 'Duke Gateway did not respond in time. This does not show that your key is invalid. '
        message += ('Check Duke service availability or contact Duke OIT.' if probing else 'Try Check gateway connection without entering a key; if it still fails, check service availability or contact Duke OIT.')
    else:
        message = 'Cannot reach Duke Gateway. Check your internet connection or contact Duke OIT.'
    return CheckError(message + ' No automatic retry.')


def probe(*, metrics=None):
    """One unauthenticated GET: never sends a key, prompt or model request."""
    if metrics is not None:
        metrics.clear()
        metrics['phase'] = 'setup'
    req = request.Request(BASE + '/models', headers={'Accept': 'application/json'})
    try:
        client = opener(probe_metrics=metrics) if metrics is not None else opener()
        with client.open(req, timeout=30 if metrics is not None else 10) as response:
            status = response.status
    except error.HTTPError as exc:
        status = exc.code
        exc.close()
    except (error.URLError, OSError) as exc:
        raise connection_error(exc, probing=True) from None
    if metrics is not None:
        metrics.update(phase='http', http_status=status)
    if status in (200, 401, 403):
        return f'Duke Gateway responded (HTTP {status}). Connection works; your key and model access have not been checked. Enter your key and choose List my models.'
    raise CheckError(f'Duke Gateway responded (HTTP {status}), but the endpoint is not ready for this check. Contact Duke OIT. No key or prompt was sent.')


def api(key, route, payload=None):
    if not isinstance(key, str) or not key or len(key) > 4096 or any(c.isspace() for c in key):
        raise CheckError('Enter a valid personal Duke key; whitespace is not allowed.')
    if route not in ('/models', '/chat/completions'):
        raise CheckError('Unsupported Duke route.')
    body = None if payload is None else json.dumps(payload).encode()
    req = request.Request(BASE + route, data=body, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with opener().open(req, timeout=15 if route == '/models' else 60) as response:
            raw = response.read(1048577)
            if len(raw) > 1048576: raise CheckError('Duke response exceeded the size limit.')
            return json.loads(raw)
    except error.HTTPError as exc:
        hint = {401: 'Key rejected; check or renew it in Duke AI Dashboard.',
                403: ('Access denied for this key or request. Check key permissions in Duke AI Dashboard.' if route == '/models' else 'Access denied for this key or model. Check model permissions in Duke AI Dashboard.'),
                404: ('Model-list endpoint not found. Check the gateway service with Duke OIT.' if route == '/models' else 'Selected model or chat endpoint unavailable. Choose a chat model from the refreshed list; if it persists, contact Duke OIT. No automatic retry or substitution.'),
                429: 'Quota or rate limit reached; no automatic retry.'}.get(exc.code, 'Service or endpoint error; no automatic retry.')
        status = exc.code
        exc.close()
        raise CheckError('Duke HTTP ' + str(status) + '. ' + hint) from None
    except (error.URLError, OSError) as exc:
        raise connection_error(exc) from None
    except (ValueError, UnicodeError):
        raise CheckError('Duke returned an unreadable response. Check service availability; no automatic retry.') from None


def chat_candidate(row):
    # shortcut: aliases without capability metadata use name exclusions; validate unknown aliases with Duke.
    mode = row.get('mode') or row.get('model_info', {}).get('mode')
    if mode is not None:
        return mode == 'chat'
    name = row['id'].lower()
    return not any(part in name for part in ('rerank', 'embed', 'whisper', 'tts', 'dall-e', 'dall.e', 'image-generation', 'stable-diffusion'))


def models(key, call=api):
    try:
        rows = call(key, '/models')['data']
        if not isinstance(rows, list) or len(rows) > 1000: raise ValueError()
        for row in rows:
            name = row['id']
            if not isinstance(name, str) or not name or len(name) > 256 or any(ord(c) < 32 for c in name): raise ValueError()
            if not isinstance(row.get('model_info', {}), dict): raise ValueError()
        return sorted({row['id'] for row in rows if chat_candidate(row)})
    except (KeyError, TypeError, ValueError):
        raise CheckError('Duke returned an invalid model list.') from None


def chat(key, model, prompt, call=api):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000 or (key and key in prompt):
        raise CheckError('Enter an ordinary question of 1–4000 characters, without your key.')
    if model not in models(key, call):
        raise CheckError('Model is not in your available chat-model list. Refresh the list and choose a chat model; rerank and embedding models cannot answer questions here. No chat sent or automatic substitution.')
    data = call(key, '/chat/completions', {'model': model,
        'messages': [{'role': 'user', 'content': prompt.strip()}], 'stream': False})
    try:
        answer = data['choices'][0]['message']['content']
        if not isinstance(answer, str) or not answer.strip(): raise ValueError()
        return ('Requested: {} | Reported: {}\n{}'.format(model, data.get('model', 'unknown'), answer)).replace(key, '[redacted]')
    except (KeyError, TypeError, IndexError, ValueError):
        raise CheckError('Gateway returned no text answer.') from None


def check(key, model=None, call=api):
    if model is None:
        return "\n".join(models(key, call)) or "No models listed for this key."
    return chat(key, model, 'Name one primary color. Answer in one word.', call)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="Exact ID from GET /models; sends one fixed harmless question.")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        sys.exit("Use an interactive terminal; do not pipe a key.")
    try:
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass("Your personal Duke Gateway key (hidden): ").strip()
        if not token:
            sys.exit("Empty key; stopped.")
        print(check(token, args.model))
    except error.HTTPError as exc:
        sys.exit("Duke HTTP {}. Check key/model access, quota and endpoint. No retry.".format(exc.code))
    except CheckError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, TypeError, IndexError, getpass.GetPassWarning):
        sys.exit("Secure key input, connection or response failed; no retry.")


if __name__ == "__main__":
    main()
