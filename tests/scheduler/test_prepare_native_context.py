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


def test_direct_provider_plugin_projects_packet_history_and_preserves_empty_refresh(tmp_path):
    import os
    import subprocess
    from pathlib import Path

    plugin = Path(__file__).resolve().parents[2] / 'cointos_scheduler/native_context_plugin/index.mjs'
    backend = {'mode': 'opencode'}
    history = [
        {'role': 'user', 'content': '[#10 2026-12-31T02:00:00+11:00 agent.messages message.sent @mailbox:dashboard-chat handled=true] Check status?'},
        {'role': 'user', 'content': '[#11 2026-12-31T02:00:05+11:00 mailbox.dashboard-chat message.sent @coin] All green!'},
        {'role': 'user', 'content': '[#12 2026-12-31T02:00:10+11:00 agent.messages message.sent @mailbox:dashboard-chat handled=false] Next item?'},
    ]
    worker.prepare_native_context(tmp_path, {'context': {
        'version': 1, 'instructions': 'Persona instructions.', 'history': history,
    }}, backend)

    node_script = (
        f"import plugin from {json.dumps(plugin.as_uri())};\n"
        "let hook;\n"
        "await plugin.setup({ session: { hook: (_name, fn) => { hook = fn; } } });\n"
        "const ev = { system: [] };\n"
        "await hook(ev);\n"
        "await hook(ev);\n"  # idempotent on repeated invocation
        "console.log(JSON.stringify(ev.system));\n"
    )
    env = {**os.environ, 'COINTOS_NATIVE_CONTEXT': str(tmp_path / 'native-context.json')}
    env.pop('COINTOS_STATION_ORIENTATION', None)
    env.pop('COINTOS_OPENAI_LEASE_DIR', None)
    res = subprocess.run(['node', '--input-type=module', '-e', node_script], env=env, capture_output=True, text=True, check=True)
    parts = json.loads(res.stdout)
    assert len(parts) == 2
    assert parts[0]['text'] == 'Persona instructions.'
    assert 'handled=true] Check status?' in parts[1]['text']
    assert 'mailbox.dashboard-chat message.sent @coin] All green!' in parts[1]['text']
    assert 'handled=false] Next item?' in parts[1]['text']

    # Explicit empty refresh (history=[]) injects instructions only, no history block.
    worker.prepare_native_context(tmp_path, {'context': {
        'version': 1, 'instructions': 'Persona instructions.', 'history': [],
    }}, backend)
    res_empty = subprocess.run(['node', '--input-type=module', '-e', node_script], env=env, capture_output=True, text=True, check=True)
    parts_empty = json.loads(res_empty.stdout)
    assert [p['text'] for p in parts_empty] == ['Persona instructions.']
