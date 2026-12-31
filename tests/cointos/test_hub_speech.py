import asyncio
import json
import threading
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
        assert first == dict(partial='', finals=[], committed=0, received=offset)
        await state['hub_speech']['a'].decoder
        with pytest.raises(web.HTTPConflict):
            await send_at_wrong_offset(state)
        # Feed the remaining quiet frames in bounded chunks; the pause fires
        # mid-stream and commits the eight speech frames.
        for _ in range((speech.PAUSE - 5) // 10):
            result = await send([0] * 10)
            assert result['finals'] == [] and result['partial'] == '8'
        # The pause fires on the 37th quiet frame; the two speech frames that
        # arrive in the same request stay uncommitted for the next sentence.
        await send([0] * ((speech.PAUSE - 5) % 10) + [0, 1, 1])
        await state['hub_speech']['a'].decoder
        assert await send([1]) == dict(
            partial='2', finals=['8'], committed=45 * speech.FRAME, received=49 * speech.FRAME)
        assert await send([1, 1], True) == dict(partial='', finals=['5'], committed=51 * speech.FRAME,
                                                received=51 * speech.FRAME)
        assert state['hub_speech']['a'].finished
        await speech.shutdown(state['hub_speech'])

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
        assert not result['finals']
        await stream.decoder
        result = await stream.feed(bytes(4800), True)
        assert result['finals'] == ['hello']

    with patch.object(speech.Stream, 'decisions', decisions), patch.object(speech, 'decode', return_value='hello') as decode:
        asyncio.run(run())
        decode.assert_called_once()


def test_slow_asr_does_not_block_ingestion_or_queue_stale_previews():
    entered, release = threading.Event(), threading.Event()
    sizes = []

    def decode(data):
        sizes.append(len(data))
        entered.set()
        assert release.wait(3)
        return str(len(data))

    async def decisions(self, frames):
        return frames[::speech.FRAME]

    async def run():
        stream = speech.Stream(0)
        try:
            await stream.feed(PCM([1]*8).data, False)
            assert await asyncio.to_thread(entered.wait, 1)
            for i in range(1, 11):
                result = await asyncio.wait_for(stream.feed(PCM([1]*8).data, False), .5)
                assert result['received'] == (i+1)*8*speech.FRAME
            assert sizes == [8*speech.FRAME]
        finally:
            release.set()
        await stream.decoder
        assert sizes == [8*speech.FRAME, 88*speech.FRAME]
        assert stream.partial == str(88*speech.FRAME)

    with patch.object(speech.Stream, 'decisions', decisions), patch.object(speech, 'decode', decode):
        asyncio.run(run())


def test_duplicate_inflight_pause_and_finish_are_exact_receipts_without_redecode():
    async def decisions(self, frames):
        await asyncio.sleep(0)
        return frames[::speech.FRAME]

    async def run():
        streams = {}

        async def send(frame, data, finish=False):
            req = SimpleNamespace(content_type='audio/pcm', content=PCM(data),
                                  query=dict(live='b', offset=str(frame*speech.FRAME), start=str(int(not frame)),
                                             finish=str(int(finish)), replay=str(len(data)*speech.FRAME)))
            return json.loads((await speech.dictate(req, streams)).body)

        with pytest.raises(web.HTTPGone):
            await send(24, [1])
        await asyncio.gather(send(0, [1]*8+[0]*16), send(0, [1]*8+[0]*16))
        await send(24, [0]*21)
        await streams['b'].decoder
        first = await send(45, [1]*5)
        assert first['finals'] == ['8'] and first['committed'] == 45*speech.FRAME
        assert first == await send(45, [1]*5)
        assert not (await send(50, [1]))['finals']
        a, b = await asyncio.gather(send(51, [], True), send(51, [], True))
        assert a == b and a['finals'] == ['6']
        await speech.shutdown(streams)

    with patch.object(speech.Stream, 'decisions', decisions), patch.object(
            speech, 'decode', side_effect=lambda data: str(sum(data[::speech.FRAME]))) as decode:
        asyncio.run(run())
        assert decode.call_count == 2


def test_silent_pause_chunks_do_not_redecode_previews_or_starve_final():
    decode_calls = []

    async def decisions(self, frames):
        return frames[::speech.FRAME]

    def fake_decode(data):
        decode_calls.append(len(data))
        return f'w{len(data)}'

    async def run():
        stream = speech.Stream(0)
        # Speech burst schedules 1 preview.
        await stream.feed(PCM([1] * 8).data, False)
        await stream.decoder
        assert len(decode_calls) == 1
        # Feed 30 silent frames across 3 chunks (< PAUSE=37): must NOT trigger redundant previews.
        for _ in range(3):
            await stream.feed(PCM([0] * 10).data, False)
            if stream.decoder:
                await stream.decoder
        assert len(decode_calls) == 1
        # Complete the pause: triggers exactly 1 final decode.
        await stream.feed(PCM([0] * (speech.PAUSE - 30)).data, False)
        await stream.decoder
        assert len(decode_calls) == 2
        res = await stream.feed(b'', True)
        assert res['finals'] == [f'w{(8 + speech.PAUSE) * speech.FRAME}']

    with patch.object(speech.Stream, 'decisions', decisions), patch.object(speech, 'decode', fake_decode):
        asyncio.run(run())


def test_previews_are_bounded_by_split_bytes_and_never_starve_final_commits():
    entered, release = threading.Event(), threading.Event()
    decoded_sizes = []

    def slow_decode(data):
        decoded_sizes.append(len(data))
        if len(decoded_sizes) == 1:
            entered.set()
            assert release.wait(3)
        return str(len(data))

    async def decisions(self, frames):
        return frames[::speech.FRAME]

    async def run():
        stream = speech.Stream(0)
        try:
            # Start a slow preview decode.
            await stream.feed(PCM([1] * 8).data, False)
            assert await asyncio.to_thread(entered.wait, 1)
            # While slow preview is running, complete a pause (final) AND start new speech.
            await stream.feed(PCM([0] * speech.PAUSE + [1] * 4).data, False)
            assert len(stream.boundaries) == 1
        finally:
            release.set()
        await stream.decoder
        # Final committed BEFORE the new sentence's preview (never starved by previews).
        assert decoded_sizes == [8 * speech.FRAME, (8 + speech.PAUSE) * speech.FRAME, 4 * speech.FRAME]
        assert stream.finals == [str((8 + speech.PAUSE) * speech.FRAME)]
        assert stream.partial == str(4 * speech.FRAME)

        # Long continuous speech bounds every single decode to <= SPLIT_BYTES + 1 second chunk.
        stream2 = speech.Stream(0)
        max_seen = 0
        def measure(data):
            nonlocal max_seen
            max_seen = max(max_seen, len(data))
            return 'ok'
        with patch.object(speech, 'decode', measure):
            for _ in range(25):
                await stream2.feed(PCM([1] * 31).data, False)  # ~1s of speech per chunk
                if stream2.decoder:
                    await stream2.decoder
            await stream2.feed(b'', True)
        assert max_seen <= speech.SPLIT_BYTES + speech.FRAME

    with patch.object(speech.Stream, 'decisions', decisions), patch.object(speech, 'decode', slow_decode):
        asyncio.run(run())
