import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
import pytest

from cointos import service, storage


def test_transcript_is_paired_paged_and_exports_thinking(tmp_path):
    state = dict(root=storage.initialize(tmp_path))
    with storage.transaction(tmp_path) as db:
        storage.put(db, 'identities', 'worker', {'id': 'worker', 'instance': 'session'})
    messages = [{'role': 'user', 'text': str(i)} for i in range(30)]
    messages.append({'info': {'role': 'assistant'}, 'parts': [
        {'type': 'reasoning', 'text': 'private'},
        {'type': 'tool', 'tool': 'read', 'state': {'input': 'path', 'output': 'value' * 200}},
        {'type': 'text', 'text': 'done'}]})
    request = SimpleNamespace(method='GET', query={'to': 'worker'})
    route = ['dashboard', 'chat', 'transcript']
    with patch.object(service, 'runtime', AsyncMock(return_value={'data': {'messages': messages}})) as runtime:
        with pytest.raises(web.HTTPNotFound):
            asyncio.run(service._chat(request, state, route, {}))
        runtime.assert_not_called()
        page = asyncio.run(service._chat(request, state, route, {}, paired=True))
        runtime.assert_awaited_once_with(state, 'instances/session/transcript')
        assert json.loads(page.text)['before'] == 1
        assert json.loads(page.text)['total'] == 31
        assert 'Thinking' in page.text and 'private' in page.text
        assert all(x in page.text for x in ('read', 'path', 'value' * 200, 'done'))
        request.query['before'] = '1'
        first = asyncio.run(service._chat(request, state, route, {}, paired=True))
        assert json.loads(first.text)['rows'][-1]['text'] == '0'
