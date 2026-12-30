import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
import pytest

from cointos import hub_speech as speech, service


class PCM:
    def __init__(self, frames):
        self.data = b''.join(bytes([value]) * speech.FRAME for value in frames)

    async def iter_chunked(self, size):
        yield self.data[:13]
        yield self.data[13:]


def test_pause_commits_once_then_release_flushes_only_remaining_speech():
    async def decisions(self, frames):
        return frames[::speech.FRAME]

    async def run():
        state = {}
        offset = 0

        async def send(frames, finish=False):
            nonlocal offset
            req = SimpleNamespace(method='POST', content_type='audio/pcm', content=PCM(frames),
                                  query=dict(live='a', offset=str(offset), start=str(int(not offset)),
                                             finish=str(int(finish))))
            reply = await service._chat(req, state, ['dashboard', 'chat', 'dictate'], {}, paired=True)
            offset += len(req.content.data)
            return json.loads(reply.body)

        first = await send([1] * 8 + [0] * 5)
        assert first == dict(partial='8', finals=[], committed=0)
        with pytest.raises(web.HTTPConflict):
            await send_at_wrong_offset(state)
        # Feed the remaining quiet frames in bounded chunks; the pause fires
        # mid-stream and commits the eight speech frames.
        for _ in range((speech.PAUSE - 5) // 10):
            assert (await send([0] * 10))['finals'] == []
        # The pause fires on the 37th quiet frame; the two speech frames that
        # arrive in the same request stay uncommitted for the next sentence.
        assert await send([0] * ((speech.PAUSE - 5) % 10) + [0, 1, 1]) == dict(
            partial='2', finals=['8'], committed=45 * speech.FRAME)
        assert await send([1, 1, 1], True) == dict(partial='', finals=['5'], committed=51 * speech.FRAME)
        assert not state['hub_speech']

    async def send_at_wrong_offset(state):
        req = SimpleNamespace(content_type='audio/pcm', content=PCM([1]), query=dict(live='a', offset='0'))
        await speech.dictate(req, state['hub_speech'])

    with patch.object(speech.Stream, 'decisions', decisions), patch.object(
            speech, 'decode', lambda data: str(sum(data[::speech.FRAME]))):
        asyncio.run(run())


def test_long_speech_crosses_decode_budget_without_publishing_or_skipping_audio():
    async def decisions(self, frames):
        return bytes([1]) * (len(frames) // speech.FRAME)

    async def run():
        stream = speech.Stream(0)
        for _ in range(65):
            result = await stream.feed(b'x' * 32000, False)
            assert not result['finals'] and not result['committed']
        result = await stream.feed(b'yy', True)
        assert sum(map(int, result['finals'][0].split())) == 65 * 32000 + 2

    with patch.object(speech.Stream, 'decisions', decisions), patch.object(speech, 'decode', lambda data: str(len(data))):
        asyncio.run(run())


def test_release_after_pause_does_not_transcribe_silence_twice():
    async def decisions(self, frames):
        return frames[::speech.FRAME]

    async def run():
        stream = speech.Stream(0)
        result = await stream.feed(PCM([1] * 5 + [0] * speech.PAUSE).data, False)
        assert result['finals'] == ['hello']
        result = await stream.feed(bytes(4800), True)
        assert result['finals'] == []

    with patch.object(speech.Stream, 'decisions', decisions), patch.object(speech, 'decode', return_value='hello') as decode:
        asyncio.run(run())
        decode.assert_called_once()
