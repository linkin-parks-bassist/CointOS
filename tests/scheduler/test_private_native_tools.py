"""Qualification test for standard OpenCode private-client MCP/tool roundtrip."""
import pytest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from cointos_scheduler import private_session

pytestmark = pytest.mark.slow

PROMPT_MARKER = 'GENERATED-PRIVATE-PROMPT-MARKER'
MCP_RESULT_MARKER = 'GENERATED-MCP-RESULT-CANARY'
FINAL_CANARY = 'GENERATED-PRIVATE-MCP-OK'

MCP_SERVER = f'''import json, sys
for line in sys.stdin:
    r = json.loads(line)
    if 'id' not in r:
        continue
    method = r['method']
    if method == 'initialize':
        result = {{
            'protocolVersion': r['params']['protocolVersion'],
            'capabilities': {{'tools': {{}}}},
            'serverInfo': {{'name': 'generated', 'version': '1'}},
        }}
    elif method == 'tools/list':
        result = {{
            'tools': [{{
                'name': 'check',
                'description': 'Generated fixture check',
                'inputSchema': {{
                    'type': 'object',
                    'properties': {{}},
                    'additionalProperties': False,
                }},
            }}],
        }}
    elif method == 'tools/call':
        result = {{
            'content': [{{
                'type': 'text',
                'text': json.dumps({{'ok': True, 'marker': {MCP_RESULT_MARKER!r}}}),
            }}],
        }}
    else:
        result = {{}}
    print(json.dumps({{'jsonrpc': '2.0', 'id': r['id'], 'result': result}}), flush=True)
'''


@unittest.skipUnless(private_session.BINARY.is_file(), 'standard OpenCode unavailable')
class PrivateNativeTools(unittest.TestCase):
    def test_private_client_executes_generated_mcp_tool_roundtrip_without_persistent_logs(self):
        headers = []
        bodies = []

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                headers.append(dict(self.headers))
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                bodies.append(body)
                if any(m.get('role') == 'tool' for m in body['messages']):
                    delta = {'role': 'assistant', 'content': FINAL_CANARY}
                    reason = 'stop'
                else:
                    code = ('const found = search({namespace:"generated"}); '
                            'if (!found.items.some(t => t.path === "tools.generated.check")) '
                            'throw Error("generated.check missing"); '
                            'return await tools.generated.check({})')
                    delta = {
                        'role': 'assistant',
                        'tool_calls': [{
                            'index': 0,
                            'id': 'generated_call',
                            'type': 'function',
                            'function': {
                                'name': 'execute',
                                'arguments': json.dumps({'code': code}),
                            },
                        }],
                    }
                    reason = 'tool_calls'
                chunk = {
                    'id': 'generated',
                    'object': 'chat.completion.chunk',
                    'created': 1,
                    'model': 'default',
                    'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}],
                }
                end = {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': reason}]}
                raw = (
                    'data: ' + json.dumps(chunk) + '\n\n'
                    'data: ' + json.dumps(end) + '\n\n'
                    'data: [DONE]\n\n'
                ).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        with tempfile.TemporaryDirectory(prefix='cointos-private-', dir='/dev/shm') as temp:
            root = Path(temp)
            mcp_script = root / 'mcp_server.py'
            mcp_script.write_text(MCP_SERVER)
            generated_settings = {
                'mcp': {
                    'servers': {
                        'generated': {
                            'type': 'local',
                            'command': [sys.executable, str(mcp_script)],
                        },
                    },
                },
                'permission': {
                    '*': 'deny',
                    'execute': 'allow',
                    'generated_*': 'allow',
                },
                'providers': {
                    'hosted-fixture': {
                        'package': '@opencode/ai/providers/openai-compatible',
                        'settings': {
                            'baseURL': 'http://127.0.0.1:1/v1',
                            'apiKey': 'HOSTED-FIXTURE-DENIED',
                        },
                    },
                },
            }
            with patch.object(private_session, 'configured_settings', return_value=generated_settings), \
                    patch.object(private_session, 'configured_cli', return_value={}):
                env = private_session.environment(
                    root,
                    'http://127.0.0.1:' + str(server.server_port),
                    'GENERATED-BOUND',
                    'fixture',
                    root,
                )

            config_text = (root / 'opencode.json').read_text()
            config = json.loads(config_text)
            self.assertEqual(set(config['providers']), {'runtime-local'})
            self.assertNotIn('HOSTED-FIXTURE-DENIED', config_text)
            self.assertEqual(
                config['providers']['runtime-local']['package'],
                '@opencode/ai/providers/openai-compatible',
            )
            self.assertEqual(
                config['mcp']['servers']['generated']['command'],
                [sys.executable, str(mcp_script)],
            )
            self.assertEqual(env['OPENCODE_DB'], ':memory:')

            prompt = f'{PROMPT_MARKER}: use generated.check via execute, then finish.'
            process = subprocess.Popen(
                [str(private_session.BINARY), 'run', '--standalone', '--log-level', 'none', prompt],
                cwd=root,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                stdout, stderr = process.communicate(timeout=30)
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if process.poll() is None:
                    process.wait(timeout=5)
                if process.stdout is not None:
                    process.stdout.close()
                if process.stderr is not None:
                    process.stderr.close()

            self.assertEqual(process.returncode, 0, stderr[-2000:])
            self.assertIn(FINAL_CANARY, stdout)
            self.assertEqual(len(bodies), 2)
            self.assertEqual(headers[0].get('Authorization'), 'Bearer GENERATED-BOUND')
            self.assertEqual(headers[1].get('Authorization'), 'Bearer GENERATED-BOUND')

            system = '\n'.join(
                str(m.get('content', ''))
                for m in bodies[0]['messages']
                if m.get('role') in ('system', 'developer')
            )
            self.assertIn('Code Mode tools', system)
            self.assertIn('generated', system)  # Partial catalogs expose the namespace; execute checks discovery.
            self.assertIn('execute', [tool['function']['name'] for tool in bodies[0]['tools']])

            tool_results = [m for m in bodies[1]['messages'] if m.get('role') == 'tool']
            self.assertTrue(
                any(MCP_RESULT_MARKER in json.dumps(m.get('content')) for m in tool_results),
                tool_results,
            )

            self.assertEqual(list(root.rglob('*.db*')), [])
            self.assertEqual(list(root.rglob('*.sqlite*')), [])
            log_path = root / 'data/opencode/log/opencode.log'
            self.assertEqual(log_path.resolve(), Path('/dev/null'))
            self.assertFalse(log_path.read_bytes())
            for path in root.rglob('*'):
                if path.is_symlink() or not path.is_file():
                    continue
                self.assertNotIn(PROMPT_MARKER.encode(), path.read_bytes(), str(path))


if __name__ == '__main__':
    unittest.main()
