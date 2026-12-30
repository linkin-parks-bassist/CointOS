"""Plain scheduler inputs preserve the retained direct-provider identity."""
import json
from cointos_scheduler import worker


def test_plain_followup_preserves_prepared_identity(tmp_path):
    backend = {'mode': 'opencode'}
    worker.prepare_native_context(tmp_path, {'context': {'version': 1, 'instructions': 'Generated identity.'}}, backend)
    before = (tmp_path / 'native-context.json').read_bytes()
    for request in ({'text': 'Plain followup'}, {'text': 'Plain followup', 'context': None}):
        worker.prepare_native_context(tmp_path, request, backend)
        assert (tmp_path / 'native-context.json').read_bytes() == before
    assert json.loads(before)['instructions'] == 'Generated identity.'


def test_first_plain_input_does_not_require_or_manufacture_a_context_packet(tmp_path):
    worker.prepare_native_context(tmp_path, {'text': 'Generated plain request'}, {'mode': 'opencode'})
    assert not (tmp_path / 'native-context.json').exists()


def test_direct_provider_history_stays_out_of_system_and_imports_at_message_boundary(tmp_path, monkeypatch):
    import os
    import subprocess
    from pathlib import Path

    plugin = Path(__file__).resolve().parents[2] / 'cointos_scheduler/native_context_plugin/index.mjs'
    backend = {'mode': 'opencode'}
    history_items = [
        {'role': 'user', 'content': '[#10 2026-12-31T02:00:00+11:00 agent.messages message.sent @mailbox:dashboard-chat handled=true] Check status?'},
        {'role': 'assistant', 'content': 'All green!'},
        {'role': 'user', 'content': '[#12 2026-12-31T02:00:10+11:00 agent.messages message.sent @mailbox:dashboard-chat handled=false] Next item?'},
    ]
    req = {'context': {'version': 1, 'instructions': 'Persona instructions.', 'history': history_items}}
    worker.prepare_native_context(tmp_path, req, backend)

    # 1. native-context.json and plugin hook NEVER elevate conversation history into event.system (even on repeated hooks).
    saved = json.loads((tmp_path / 'native-context.json').read_text())
    assert 'history' not in saved
    node_script = (
        f"import plugin from {json.dumps(plugin.as_uri())};\n"
        "let hook;\n"
        "await plugin.setup({ session: { hook: (_name, fn) => { hook = fn; } } });\n"
        "const ev = { system: [] };\n"
        "await hook(ev);\n"
        "await hook(ev);\n"
        "console.log(JSON.stringify(ev.system));\n"
    )
    env = {**os.environ, 'COINTOS_NATIVE_CONTEXT': str(tmp_path / 'native-context.json')}
    env.pop('COINTOS_STATION_ORIENTATION', None)
    env.pop('COINTOS_OPENAI_LEASE_DIR', None)
    res = subprocess.run(['node', '--input-type=module', '-e', node_script], env=env, capture_output=True, text=True, check=True)
    parts = json.loads(res.stdout)
    assert [p['text'] for p in parts] == ['Persona instructions.']

    # 2. seed_native_history replaces an empty session (even one with a model-switched marker) via DELETE + import + model.
    instance = {'id': 'inst1', 'session': 'ses_1', 'title': 'Coin', 'station': {'directory': str(tmp_path)}}
    native_messages = [{'type': 'model-switched'}]
    calls = []

    monkeypatch.setattr(worker, 'history', lambda url, pw, ses: list(native_messages))

    def fake_native(url, pw, path, payload=None, method=None, **kwargs):
        calls.append((method or ('POST' if payload is not None else 'GET'), path, payload))
        if method == 'DELETE' and path == 'session/ses_1':
            native_messages.clear()
        elif path == 'experimental/session/import':
            native_messages.extend(payload['messages'])
        return {'ok': True}

    monkeypatch.setattr(worker, 'native', fake_native)

    assert worker.seed_native_history('http://127.0.0.1:1', 'pw', instance, req, backend) is True
    assert [c[:2] for c in calls] == [
        ('DELETE', 'session/ses_1'),
        ('POST', 'experimental/session/import'),
        ('POST', 'session/ses_1/model'),
    ]
    imported = calls[1][2]['messages']
    assert [m['type'] for m in imported] == ['user', 'assistant', 'user']
    assert 'handled=true] Check status?' in imported[0]['text']
    assert imported[1]['content'][0]['text'] == 'All green!'
    assert 'handled=false] Next item?' in imported[2]['text']

    # 3. Overlapping native history: repeated call (including recovery after first prompt) does NOT re-import.
    assert worker.seed_native_history('http://127.0.0.1:1', 'pw', instance, {**req, 'recovery': True}, backend) is False
    assert len(calls) == 3

    # 4. Recovery before first prompt (empty session) DOES still seed history.
    native_messages.clear()
    assert worker.seed_native_history('http://127.0.0.1:1', 'pw', instance, {**req, 'recovery': True}, backend) is True
    assert len(calls) == 6

    # 5. Explicit empty refresh (history=[]) on an empty session imports nothing.
    native_messages.clear()
    empty_req = {'context': {'version': 1, 'instructions': 'Persona instructions.', 'history': []}}
    assert worker.seed_native_history('http://127.0.0.1:1', 'pw', instance, empty_req, backend) is False
    assert len(calls) == 6


import pytest


@pytest.mark.slow
def test_real_opencode_seed_native_history_into_existing_empty_session(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    import threading
    import pytest

    native_bin = Path.home() / '.opencode/bin/opencode'
    if not native_bin.is_file():
        pytest.skip('native OpenCode unavailable')

    payloads = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            payloads.append(body)
            chunk = {'id': 'gen', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'default',
                     'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'OK.'}, 'finish_reason': None}]}
            end = {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}
            raw = ('data: ' + json.dumps(chunk) + '\n\ndata: ' + json.dumps(end) + '\n\ndata: [DONE]\n\n').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    prov = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    threading.Thread(target=prov.serve_forever, kwargs={'poll_interval': .01}, daemon=True).start()
    try:
        proj = tmp_path / 'proj'
        proj.mkdir()
        backend = {'mode': 'opencode', 'provider': 'generated', 'model': 'default', 'provider_config': {
            'package': '@opencode/ai/providers/openai-compatible',
            'settings': {'baseURL': f'http://127.0.0.1:{prov.server_port}/v1', 'apiKey': 'k'},
            'models': {'default': {'limit': {'context': 32768, 'output': 1024}}}}}
        inst = {'id': 'fix', 'session': 'ses_real_seed', 'backend': 'fix', 'lifetime': 'job',
                'title': 'Seed Probe', 'station': {'directory': str(proj), 'tools': []}}
        cfg = {'backends': {'fix': backend}, 'opencode_binary': str(native_bin)}
        items = [
            {'role': 'user', 'content': '[#10 handled=true] First msg'},
            {'role': 'assistant', 'content': 'First reply'},
            {'role': 'user', 'content': '[#12 handled=false] Second msg'},
        ]
        req = {'context': {'version': 1, 'instructions': 'Sys inst.', 'history': items}}
        worker.prepare_native_context(tmp_path, req, backend)
        proc, url, _ = worker.launch(tmp_path, inst, cfg, 'http://127.0.0.1:1', 'tok')
        pw = (tmp_path / 'password').read_text()
        try:
            # Mirror worker.py:975-989: create empty session AND set model before seed_native_history.
            worker.native(url, pw, 'session', {'id': inst['session'], 'title': 'Seed Probe', 'directory': str(proj)})
            worker.native(url, pw, f"session/{inst['session']}/model", {'model': worker.session_model(cfg, inst)})
            assert worker.seed_native_history(url, pw, inst, req, backend, config=cfg) is True
            # Verify subsequent prompt sees imported history in exact roles/order and NOT in system.
            worker.native(url, pw, f"session/{inst['session']}/prompt", {'text': 'Wake handoff.', 'resume': True})
            worker.native(url, pw, f"experimental/session/{inst['session']}/wait", {})
            assert len(payloads) == 1
            msgs = payloads[0]['messages']
            sys_text = '\n'.join(str(m.get('content', '')) for m in msgs if m['role'] in ('system', 'developer'))
            assert 'First msg' not in sys_text and 'First reply' not in sys_text
            conv = [(m['role'], str(m.get('content', ''))) for m in msgs if m['role'] in ('user', 'assistant')]
            assert conv == [
                ('user', '[#10 handled=true] First msg'),
                ('assistant', 'First reply'),
                ('user', '[#12 handled=false] Second msg'),
                ('user', 'Wake handoff.'),
            ]
        finally:
            if proc.poll() is None:
                proc.terminate()
    finally:
        prov.shutdown()
        prov.server_close()
