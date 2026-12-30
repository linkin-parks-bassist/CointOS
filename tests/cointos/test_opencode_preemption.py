"""Exercise the inbox plugin without user speech, external providers or live sessions."""
import base64
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

import pytest

from cointos_scheduler import worker

pytestmark = pytest.mark.slow
NATIVE = Path.home() / '.opencode/bin/opencode'


@pytest.mark.skipif(not shutil.which('node'), reason='Node unavailable')
def test_preemption_batches():
    subprocess.run(['node', Path(__file__).with_name('opencode_preemption_test.mjs')], check=True, timeout=10)


@pytest.mark.skipif(not NATIVE.is_file(), reason='OpenCode unavailable')
@pytest.mark.parametrize('mode', ['generation', 'shell', 'mcp'])
def test_native_preemption(tmp_path, mode):
    events = Queue()
    requests = Queue()
    release = threading.Event()
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            if 'follow=1' not in self.path:
                self.end_headers()
                self.wfile.write(b'[]')
                return
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            while (seq := events.get()) is not None:
                event = dict(seq=seq, id=f'speech_{seq}', stream='voice.0123456789abcdef',
                             type='words', brief=f'Generated correction {seq}')
                if mode != 'mcp':
                    event.update(stream='agent.messages', type='message.sent', id=f'evt_{seq}')
                if seq == 1:
                    event['preempt'] = False
                self.wfile.write(f'id: {seq}\ndata: {json.dumps(event)}\n\n'.encode())
                self.wfile.flush()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if self.path == '/external_sessions':
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(id=body['id'], token='fixture')).encode())
                return
            calls.append(body)
            first = len(calls) == 1
            requests.put(body)
            reason = 'stop'
            delta = dict(role='assistant', content='Fixture finished')
            if first and mode == 'generation':
                release.wait(15)
                return
            if first and mode == 'shell':
                command = 'touch started; while [ ! -f release ]; do sleep .05; done; echo BACKGROUND_RESULT; touch completed'
                tool = dict(name='shell', arguments=json.dumps(dict(command=command, description='Fixture command')))
                delta = dict(role='assistant', tool_calls=[dict(index=0, id='fixture', type='function', function=tool)])
                reason = 'tool_calls'
            if first and mode == 'mcp':
                code = 'return await tools.generated.wait_for_events({})'
                tool = dict(name='execute', arguments=json.dumps(dict(code=code)))
                delta = dict(role='assistant', tool_calls=[dict(index=0, id='fixture', type='function', function=tool)])
                reason = 'tool_calls'
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            for part, finish in [(delta, None), ({}, reason)]:
                chunk = dict(id='generated', object='chat.completion.chunk', created=1, model='default',
                             choices=[dict(index=0, delta=part, finish_reason=finish)])
                self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode())
            self.wfile.write(b'data: [DONE]\n\n')

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}'
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    station = {'directory': str(tmp_path), 'tools': ['shell']}
    if mode == 'mcp':
        from tests.scheduler.test_native_blocking_wait import MCP
        (tmp_path / 'mcp.py').write_text(MCP)
        station['mcp'] = {'generated': {'type': 'local', 'command': [sys.executable, str(tmp_path / 'mcp.py')]}}
    settings = worker.settings({'station': station, 'backend': 'fixture'},
                               url, 'generated', {'backends': {'fixture': {}}})
    plugin = tmp_path / 'plugins/cointos-inbox'
    plugin.mkdir(parents=True)
    shutil.copy(Path(__file__).resolve().parents[2] / 'cointos/opencode_inbox_plugin.mjs', plugin / 'index.mjs')
    (plugin / 'package.json').write_text('{"type":"module"}')
    settings['plugins'] = [str(plugin)]
    (tmp_path / 'opencode.json').write_text(json.dumps(settings))
    (tmp_path / 'models.json').write_text('{}')
    (tmp_path / 'token').write_text('fixture')
    env = dict(os.environ, OPENCODE_CONFIG=str(tmp_path / 'opencode.json'), OPENCODE_PASSWORD='generated',
               OPENCODE_DISABLE_MODELS_FETCH='1', OPENCODE_MODELS_PATH=str(tmp_path / 'models.json'),
               OPENCODE_CONFIG_PROJECT_DISABLE='1', COINTOS_ROOT=str(tmp_path), COINTOS_URL=url)
    for key in ('DATA', 'CONFIG', 'STATE', 'CACHE'):
        env[f'XDG_{key}_HOME'] = str(tmp_path / key.lower())
    env.pop('COINTOS_OPENCODE_TUI', None)
    process = subprocess.Popen([str(NATIVE), 'serve', '--stdio', '--port', str(port)],
                               cwd=tmp_path, env=env, stdin=subprocess.PIPE)

    def api(path, body=None):
        auth = base64.b64encode(b'opencode:generated').decode()
        req = Request(f'http://127.0.0.1:{port}/api/' + path, json.dumps(body).encode() if body is not None else None,
                      {'Authorization': 'Basic ' + auth, 'Content-Type': 'application/json'})
        with urlopen(req, timeout=5) as response:
            return json.loads(response.read() or 'null')

    try:
        for _ in range(100):
            try:
                api('info')
                break
            except OSError:
                time.sleep(.05)
        sid = api('session', {'title': 'Fixture', 'location': {'directory': str(tmp_path)}, 'agent': 'build'})['data']['id']
        api(f'session/{sid}/prompt', {'text': 'Generated fixture', 'resume': True})
        first = requests.get(timeout=8)
        if mode in ('shell', 'mcp'):
            marker = tmp_path / ('started' if mode == 'shell' else 'waiting')
            for _ in range(150):
                if marker.exists():
                    break
                time.sleep(.02)
            assert marker.exists(), ([t['function']['name'] for t in first['tools']], str(calls[-1]['messages'][-1])[:500])
        events.put(1)
        for _ in range(100):
            pending = api(f'session/{sid}/inbox')['data']
            if pending:
                break
            time.sleep(.02)
        assert 'Generated correction 1' in json.dumps(pending)
        time.sleep(.1)  # Allow an erroneous interrupt to reach the provider.
        assert requests.empty()
        events.put(2)
        reply = requests.get(timeout=5)
        contents = json.dumps(reply['messages'])
        assert contents.index('Generated correction 1') < contents.index('Generated correction 2')
        if mode == 'shell':
            assert not (tmp_path / 'completed').exists()
            (tmp_path / 'release').touch()
            result = requests.get(timeout=6)
            assert (tmp_path / 'completed').exists()
            assert 'BACKGROUND_RESULT' in str(result['messages'][-1])
        api(f'experimental/session/{sid}/wait', {})
        events.put(3)
        idle = requests.get(timeout=5)
        assert json.dumps(idle['messages']).count('Generated correction 3') == 1
    finally:
        release.set()
        (tmp_path / 'release').touch()
        events.put(None)
        process.terminate()
        process.wait(timeout=10)
        process.stdin.close()
        server.shutdown()
        server.server_close()
