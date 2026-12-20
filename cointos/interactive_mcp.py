"""Session-aware CointOS MCP transport shared by interactive agent harnesses.

On startup, registers the current harness session as a temporary external
ephemeral agent with CointOS (minting a session-scoped bearer token
and temporary private knowledge tree), then serves the cointos MCP protocol
over stdio. Cleanly disconnects the ephemeral when the session closes.
"""
import argparse
import atexit
import json
import os
from pathlib import Path
import secrets
import sys
import threading
from cointos_scheduler.client import call
from . import mcp


def _events_endpoint(profile='cointel'):
    home = Path.home()
    url = os.environ.get('COINTOS_URL')
    root = Path(os.environ.get('COINTOS_ROOT', str(home / '.local/state/cointos' / profile))).expanduser()
    if not url:
        env_file = home / '.config/cointos' / f'{profile}.env'
        port = '4222'
        if env_file.is_file():
            for line in env_file.read_text().splitlines():
                if line.startswith('COINTOS_PORT='):
                    port = line.split('=', 1)[1].strip()
                    break
        url = f'http://127.0.0.1:{port}'
    token_file = root / 'token'
    admin_token = token_file.read_text().strip() if token_file.is_file() else ''
    return url, admin_token


def register_session(profile='cointel', *, client='opencode', session_id=None):
    url, admin_token = _events_endpoint(profile)
    if not admin_token:
        return None, url, admin_token
    session_key = 'CODEX_THREAD_ID' if client == 'codex' else 'OPENCODE_SESSION_ID'
    session_id = session_id or os.environ.get(session_key) or ('interactive_' + secrets.token_hex(8))
    label = 'Codex' if client == 'codex' else 'OpenCode'
    locality = os.environ.get('COINTOS_SESSION_LOCALITY', 'hosted')
    provider = os.environ.get('COINTOS_SESSION_PROVIDER', 'local' if locality == 'local' else 'openai' if client == 'codex' else 'github-copilot')
    body = {
        'id': session_id,
        'directory': os.getcwd(),
        'locality': locality,
        'provider': provider,
        'client': client,
        'pid': os.getpid(),
        'ppid': os.getppid(),
        'title': f'{label} ({Path(os.getcwd()).name})',
    }
    try:
        reg = call(url, admin_token, 'external_sessions', body, timeout=5)
        return reg, url, admin_token
    except Exception:
        return None, url, admin_token


def _disconnect(url, admin_token, registration):
    body = {key: registration[key] for key in ('registration_id',) if key in registration}
    try:
        call(url, admin_token, f"external_sessions/{registration['id']}/disconnect", body, timeout=3)
    except Exception:
        pass


class CodexBindings:
    """Bind each host-supplied thread ID independently of an MCP process lifetime."""
    def __init__(self, profile, url, admin_token):
        self.profile, self.url, self.admin_token = profile, url, admin_token
        self.relays = {}
        self.stop = threading.Event()

    def bind(self, request):
        if request.get('method') != 'tools/call':
            return None
        meta = request.get('params', {}).get('_meta', {})
        thread = meta.get('threadId') or os.environ.get('CODEX_THREAD_ID')
        if not thread:
            return None
        if thread not in self.relays:
            from . import codex_inbox
            bound, _, _ = register_session(self.profile, client='codex', session_id=thread)
            if not bound:
                raise ValueError('Could not bind Codex thread to CointOS')
            relay = threading.Thread(target=codex_inbox.follow,
                args=(self.url, self.admin_token, bound['id'], thread, self.stop), daemon=True)
            self.relays[thread] = (bound, relay)
            relay.start()
        return self.relays[thread][0]['token']

    def close(self):
        self.stop.set()
        for bound, relay in self.relays.values():
            _disconnect(self.url, self.admin_token, bound)


def main(client='opencode', argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', default=os.environ.get('COINTOS_PROFILE', 'cointel'))
    args = parser.parse_args(argv)

    reg, url, admin_token = register_session(args.profile, client=client)
    if reg:
        os.environ['COINTOS_URL'] = reg['url']
        os.environ['COINTOS_TOKEN'] = reg['token']
        os.environ['COINTOS_EPHEMERAL_ID'] = reg['id']
        os.environ['COINTOS_TEMP_KNOWLEDGE'] = reg['knowledge_tree']
        if client == 'opencode' and not os.environ.get('OPENCODE_SESSION_ID'):
            root = Path(os.environ.get('COINTOS_ROOT', str(Path.home() / '.local/state/cointos' / args.profile))).expanduser()
            os.environ['COINTOS_SESSION_FILE'] = str(root / f'active_opencode_{os.getppid()}.json')

        def _cleanup():
            _disconnect(url, admin_token, reg)

        atexit.register(_cleanup)
        bindings = CodexBindings(args.profile, url, admin_token) if client == 'codex' else None
        try:
            mcp.main(request_observer=bindings.bind if bindings else None)
        finally:
            if bindings:
                bindings.close()
        return

    # Graceful offline fallback: still speak MCP without crashing harness startup.
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req = json.loads(line)
        req_id = req.get('id')
        if req_id is None:
            continue
        method = req.get('method')
        if method == 'initialize':
            res = {'protocolVersion': req.get('params', {}).get('protocolVersion', '2024-11-05'),
                   'capabilities': {'tools': {}}, 'serverInfo': {'name': 'cointos', 'version': '2.0.0'}}
            sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': res}) + '\n')
        elif method == 'tools/list':
            sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': []}}) + '\n')
        elif method == 'ping':
            sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': {}}) + '\n')
        else:
            sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req_id, 'error': {'code': -32000, 'message': 'CointOS service is offline'}}) + '\n')
        sys.stdout.flush()


if __name__ == '__main__':
    main()
