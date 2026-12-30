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

    # 2. seed_native_history imports history at the native message boundary preserving user/assistant roles.
    instance = {'id': 'inst1', 'session': 'ses_1', 'title': 'Coin', 'station': {'directory': str(tmp_path)}}
    native_messages = []
    imports = []

    monkeypatch.setattr(worker, 'history', lambda url, pw, ses: list(native_messages))

    def fake_native(url, pw, path, payload=None, **kwargs):
        if path == 'experimental/session/import':
            imports.append(payload)
            native_messages.extend(payload['messages'])
        return {'ok': True}

    monkeypatch.setattr(worker, 'native', fake_native)

    assert worker.seed_native_history('http://127.0.0.1:1', 'pw', instance, req, backend) is True
    assert len(imports) == 1
    imported = imports[0]['messages']
    assert [m['type'] for m in imported] == ['user', 'assistant', 'user']
    assert 'handled=true] Check status?' in imported[0]['text']
    assert imported[1]['content'][0]['text'] == 'All green!'
    assert 'handled=false] Next item?' in imported[2]['text']

    # 3. Overlapping native history: repeated call on non-empty session does NOT re-import or duplicate.
    assert worker.seed_native_history('http://127.0.0.1:1', 'pw', instance, req, backend) is False
    assert len(imports) == 1

    # 4. Explicit empty refresh (history=[]) on an empty session imports nothing.
    native_messages.clear()
    empty_req = {'context': {'version': 1, 'instructions': 'Persona instructions.', 'history': []}}
    assert worker.seed_native_history('http://127.0.0.1:1', 'pw', instance, empty_req, backend) is False
    assert len(imports) == 1
