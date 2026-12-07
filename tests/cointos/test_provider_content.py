import json
from unittest.mock import patch

from cointos import mcp


def bridged(result, name='fixture_provider'):
    with patch.object(mcp, '_call_with_connect_retry', return_value=result), \
            patch.object(mcp, '_connection_setting', return_value='http://fixture.invalid'):
        return mcp.respond({'method': 'tools/call', 'params': {'name': name}}, token='fixture')


def test_preserve_native_provider_content_and_error_flag():
    result = {'content': [{'type': 'text', 'text': 'generated'},
                          {'type': 'image', 'mimeType': 'image/png', 'data': 'AA=='}]}
    assert bridged(result) == result
    error = {'content': [{'type': 'text', 'text': 'fixture unavailable'}], 'isError': True}
    assert bridged(error) == error


def test_other_results_preserve_json_serialization():
    for result in ({'content': 'ordinary'}, {'content': [], 'count': 0},
                   {'content': [], 'isError': 'true'},
                   {'content': [{'type': 'image', 'mimeType': 'image/png', 'data': '!'}]},
                   {'content': [{'type': 'text', 'text': 42}]}, [1, 2]):
        assert bridged(result) == {'content': [{'type': 'text', 'text': json.dumps(result)}]}
    core = {'content': [{'type': 'text', 'text': 'ordinary core payload'}]}
    assert bridged(core, 'read_event') == {'content': [{'type': 'text', 'text': json.dumps(core)}]}
