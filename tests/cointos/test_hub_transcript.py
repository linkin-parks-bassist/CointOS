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


def test_unfinished_part_is_shared_with_paired_rows_but_not_history(tmp_path):
    from cointos import chat, transcript_tail
    state = dict(root=storage.initialize(tmp_path), config={'scheduler_token_file': 'fixture', 'scheduler_url': 'fixture'})
    with storage.transaction(tmp_path) as db:
        storage.put(db, 'identities', 'worker', {'id': 'worker', 'instance': 'session'})

    async def run():
        events = asyncio.Queue()
        async def observe(*args):
            while True:
                yield await events.get()
        async def snapshot(*args):
            await asyncio.sleep(0)
            return {'data': {'messages': [{'role': 'user', 'text': 'start'}]}}
        async def read(browser=False, before=None):
            return json.loads((await chat.transcript(state, snapshot, 'worker', before, browser=browser)).text)
        with patch.object(transcript_tail.client, 'viewer_deltas', observe):
            assert (await read())['total'] == 1
            data = dict(assistantMessageID='m', ordinal=0)
            await events.put(('session.reasoning.delta', dict(data, delta='abc')))
            assert (await read())['rows'][-1] == {'label': 'Thinking', 'text': 'abc'}
            await events.put(('session.reasoning.delta', dict(data, delta=' def')))
            assert (await read(True))['messages'][-1]['parts'][0]['text'] == 'abc def'
            assert (await read(before='1'))['total'] == 1
            await events.put(('session.reasoning.ended', data))
            assert (await read())['total'] == 1
            tail = state['transcript_tails']['session']
            tail.task.cancel()
            await asyncio.gather(tail.task, return_exceptions=True)
            assert not state['transcript_tails']
    asyncio.run(run())
