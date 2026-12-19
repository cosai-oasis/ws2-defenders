"""List your Duke model IDs; --model ID makes one benign connectivity check."""
import argparse
import getpass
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


def probe():
    """One unauthenticated GET: never sends a key, prompt or model request."""
    req = request.Request(BASE + '/models', headers={'Accept': 'application/json'})
    try:
        with request.build_opener(request.ProxyHandler({}), NoRedirect()).open(req, timeout=10) as response:
            status = response.status
    except error.HTTPError as exc:
        status = exc.code
        exc.close()
    except (error.URLError, OSError) as exc:
        raise connection_error(exc, probing=True) from None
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
        with request.build_opener(request.ProxyHandler({}), NoRedirect()).open(req, timeout=15 if route == '/models' else 60) as response:
            raw = response.read(1048577)
            if len(raw) > 1048576: raise CheckError('Duke response exceeded the size limit.')
            return json.loads(raw)
    except error.HTTPError as exc:
        hint = {401: 'Key rejected; check or renew it in Duke AI Dashboard.',
                403: ('Access denied for this key or request. Check key permissions in Duke AI Dashboard.' if route == '/models' else 'Access denied for this key or model. Check model permissions in Duke AI Dashboard.'),
                429: 'Quota or rate limit reached; no automatic retry.'}.get(exc.code, 'Service or endpoint error; no automatic retry.')
        status = exc.code
        exc.close()
        raise CheckError('Duke HTTP ' + str(status) + '. ' + hint) from None
    except (error.URLError, OSError) as exc:
        raise connection_error(exc) from None
    except (ValueError, UnicodeError):
        raise CheckError('Duke returned an unreadable response. Check service availability; no automatic retry.') from None


def models(key, call=api):
    try:
        ids = {row['id'] for row in call(key, '/models')['data']}
        if len(ids) > 1000 or any(not isinstance(s, str) or not s or len(s) > 256 or any(ord(c) < 32 for c in s) for s in ids):
            raise ValueError()
        return sorted(ids)
    except (KeyError, TypeError, ValueError):
        raise CheckError('Duke returned an invalid model list.') from None


def chat(key, model, prompt, call=api):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000 or (key and key in prompt):
        raise CheckError('Enter an ordinary question of 1–4000 characters, without your key.')
    if model not in models(key, call):
        raise CheckError('ID absent from your model list; no chat sent. No automatic substitution.')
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
