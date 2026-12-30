"""Run from repo root with PYTHONPATH=. .venv/bin/python scripts/check-hub-speech-retry.py."""
import asyncio
import json
import subprocess
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from cointos import hub_speech as live


def fixture():
    words = ('We followed the river through the valley before turning north at the bridge '
             'where the railway crosses the old road from London to Cambridge ') * 14
    wav = subprocess.check_output(['espeak-ng', '--stdout', '-s', '163', words])
    raw = subprocess.check_output(['ffmpeg', '-loglevel', 'error', '-i', '-', '-ar', '16000',
                                   '-ac', '1', '-f', 's16le', '-'], input=wav)
    assert len(raw) >= 63 * live.SECOND
    return [raw[i:i+live.SECOND] for i in range(0, 63 * live.SECOND, live.SECOND)]


class Body:
    def __init__(self, data):
        self.data = data

    async def iter_chunked(self, size):
        yield self.data


async def main():
    chunks = fixture()
    old = dict(__package__='cointos', __file__=live.__file__)
    exec(subprocess.check_output(['git', 'show', '5a482478:cointos/hub_speech.py']), old)
    # Same 1 s catch-up blocks as the Android spool after a lost response.
    baseline = old['Stream'](0)
    start = perf_counter()
    try:
        for data in chunks[:60]:
            reply = await baseline.feed(data, False)
            assert not reply['finals'] and not reply['committed']
        assert baseline.prefix and reply['partial']
        print(f'baseline replay: 60s wall={perf_counter()-start:.3f}s')
        for i in range(60, 63):
            expected = await baseline.feed(chunks[i], i == 62)
    finally:
        baseline.close()
        await baseline.worker.wait()

    streams = {}

    async def send(i, key='live', replay=0):
        req = SimpleNamespace(content_type='audio/pcm', content=Body(chunks[i]),
                              query=dict(live=key, offset=str(i*live.SECOND), start=str(int(i == 0)),
                                         replay=str(replay), finish=str(int(i == 62))))
        return json.loads((await live.dictate(req, streams)).body)

    try:
        with patch.object(live, 'decode', wraps=live.decode) as decode:
            for i in range(60):
                reply = await send(i)
                assert not reply['finals'] and not reply['committed']
            await streams['live'].decoder
            stream = streams['live']
            assert stream.prefix and reply['received'] == 60 * live.SECOND
            with patch.object(stream, 'feed', wraps=stream.feed) as feed:
                count = decode.call_count
                try:
                    raise ConnectionResetError('lost chunk 60 response')
                except ConnectionResetError:
                    start = perf_counter()
                    retry = await send(59)
                    elapsed = perf_counter() - start
                assert retry == reply and feed.call_count == 0 and count == decode.call_count
                print(f'retry wall={elapsed*1000:.3f}ms feed=0 decode=0 replay_bytes=0')
            for i in range(60, 63):
                result = await send(i)
            assert result['finals'] == expected['finals'] and len(result['finals']) == 1
            count = decode.call_count
            assert await send(62) == result and count == decode.call_count
            del streams['live']
            try:
                await send(59)
            except live.web.HTTPGone:
                pass
            else:
                raise AssertionError('missing stream not detected')
            start = perf_counter()
            for i in range(63):
                recovered = await send(i, 'recovered', live.SECOND if i < 60 else 0)
                if i == 59:
                    await streams['recovered'].decoder
                    assert decode.call_count - count == 3
                    print(f'lost stream: 60s recovery={perf_counter()-start:.3f}s splits=3 previews=0')
            assert recovered == result
            print(f'63s final matches baseline and recovery: {len(result["finals"][0].split())} words')
    finally:
        await live.shutdown(streams)


if __name__ == '__main__':
    asyncio.run(main())
