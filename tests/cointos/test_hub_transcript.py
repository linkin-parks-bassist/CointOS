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


def test_full_paired_rows_keep_native_structure_and_refresh_a_racing_tool(tmp_path):
    from cointos import transcript_tail
    state = dict(root=storage.initialize(tmp_path))
    with storage.transaction(tmp_path) as db:
        storage.put(db, 'identities', 'worker', {'id': 'worker', 'instance': 'session'})
    tail = transcript_tail.Tail()
    args = {'URL_key': [False, 0, None, {}, 'Hello\nWorld']}
    output = [{'type': 'text', 'text': 'x' * 16000}, {'type': 'text', 'text': 'second'}]
    tool = {'type': 'tool', 'id': 'call', 'name': 'read', 'state': {'status': 'running', 'input': args}}
    message = {'type': 'assistant', 'id': 'a', 'content': [tool, {'type': 'reasoning', 'text': '',
               'native': {'reasoningEncryptedContent': 'not-display-text'}}, {'type': 'text', 'text': 'hel'}],
               'error': {'message': 'turn failed'}}
    calls = []

    async def runtime(_, route):
        calls.append(route)
        if len(calls) == 1:
            tail.accept('session.tool.success', {'assistantMessageID': 'a', 'id': 'call', 'content': output})
            return {'data': {'messages': []}}
        tool['state'].update(status='completed', content=output)
        return {'data': {'messages': [message]}}

    tail.accept('session.text.delta', {'assistantMessageID': 'a', 'ordinal': 2, 'delta': 'hello'})
    request = SimpleNamespace(method='GET', query={'to': 'worker', 'full': '1'})
    with patch.object(service, 'runtime', runtime), patch.object(transcript_tail, 'watch', return_value=tail):
        page = asyncio.run(service._chat(request, state, ['dashboard', 'chat', 'transcript'], {}, paired=True))
    assert calls == ['instances/session/transcript?live=1'] * 2
    result = json.loads(page.text)
    assert result['format'] == 'cointos.transcript.v1' and result['cursor'] == 0
    parts = result['messages'][0]['parts']
    assert [p['kind'] for p in parts] == ['tool-call', 'tool-output', 'reasoning', 'text', 'error']
    assert json.loads(parts[0]['text']) == args and json.loads(parts[1]['text']) == output
    assert 'not-display-text' not in page.text and parts[2]['text'] == '' and parts[3]['text'] == 'hello'
    assert parts[1]['display'] == [item['text'] for item in output]
    assert json.loads(parts[4]['text']) == message['error']
