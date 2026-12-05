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
