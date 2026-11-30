"""Session-aware CointOS MCP transport shared by interactive agent harnesses.

On startup, registers the current harness session as a temporary external
ephemeral agent with CointOS agent-events (minting a session-scoped bearer token
and temporary private knowledge tree), then serves the agent_events MCP protocol
over stdio. Cleanly disconnects the ephemeral when the session closes.
"""
import argparse
import atexit
import json
import os
from pathlib import Path
import secrets
import sys
from agent_runtime.client import call
from . import mcp


def _events_endpoint(profile='cointel'):
    home = Path.home()
    url = os.environ.get('COINTOS_EVENTS_URL')
    root = Path(os.environ.get('COINTOS_EVENTS_ROOT', str(home / '.local/state/agent-events' / profile))).expanduser()
    if not url:
        env_file = home / '.config/agent-events' / f'{profile}.env'
        port = '4222'
        if env_file.is_file():
            for line in env_file.read_text().splitlines():
                if line.startswith('AGENT_EVENTS_PORT='):
                    port = line.split('=', 1)[1].strip()
                    break
        url = f'http://127.0.0.1:{port}'
    token_file = root / 'token'
    admin_token = token_file.read_text().strip() if token_file.is_file() else ''
    return url, admin_token


def register_session(profile='cointel', *, client='opencode'):
    url, admin_token = _events_endpoint(profile)
    if not admin_token:
        return None, url, admin_token
    session_key = 'CODEX_THREAD_ID' if client == 'codex' else 'OPENCODE_SESSION_ID'
    session_id = os.environ.get(session_key) or ('interactive_' + secrets.token_hex(8))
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


def main(client='opencode', argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', default=os.environ.get('COINTOS_PROFILE', 'cointel'))
    args = parser.parse_args(argv)

    reg, url, admin_token = register_session(args.profile, client=client)
    if reg:
        os.environ['AGENT_EVENTS_URL'] = reg['url']
        os.environ['AGENT_EVENTS_TOKEN'] = reg['token']
        os.environ['COINTOS_EPHEMERAL_ID'] = reg['id']
        os.environ['COINTOS_TEMP_KNOWLEDGE'] = reg['knowledge_tree']
        if client == 'opencode' and not os.environ.get('OPENCODE_SESSION_ID'):
            root = Path(os.environ.get('COINTOS_EVENTS_ROOT', str(Path.home() / '.local/state/agent-events' / args.profile))).expanduser()
            os.environ['COINTOS_SESSION_FILE'] = str(root / f'active_opencode_{os.getppid()}.json')

        def _cleanup():
            try:
                call(url, admin_token, f"external_sessions/{reg['id']}/disconnect", {}, timeout=3)
            except Exception:
                pass

        atexit.register(_cleanup)
        mcp.main()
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
            sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req_id, 'error': {'code': -32000, 'message': 'CointOS agent-events service is offline'}}) + '\n')
        sys.stdout.flush()


if __name__ == '__main__':
    main()
