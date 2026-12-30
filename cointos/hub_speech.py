"""Paired incremental dictation. The phone owns uncommitted audio and all publication."""
import asyncio
from pathlib import Path
import struct
import tempfile
import wave

from aiohttp import web

from .chat import HEADERS
from .telegram_voice import transcribe_audio

FRAME = 1024  # 512 mono PCM16 samples, 32 ms
PAUSE = 37  # plus Silero's 100 ms hangover
SECOND = 32000


def decode(pcm):
    with tempfile.TemporaryDirectory(prefix='hub-live-') as folder:
        path = Path(folder) / 'phrase.wav'
        with wave.open(str(path), 'wb') as audio:
            audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            # Very short tails can fail the encoder or hallucinate a word on silence.
            audio.writeframes(pcm.ljust(SECOND // 2, b'\0'))
        result = transcribe_audio(path)
    if result['status'] != 'ok':
        raise web.HTTPServiceUnavailable()
    return result['text']


class Stream:
    def __init__(self, offset):
        self.offset = self.committed = offset
        self.pending = bytearray()
        self.cursor = 0
        self.quiet = None
        self.prefix = ''
        self.worker = self.timer = None
        self.busy = False

    def close(self):
        if self.timer:
            self.timer.cancel()
        if self.worker:
            self.worker.stdin.close()  # EOF also ends the worker on controller exit

    async def decisions(self, frames):
        if not frames:
            return b''
        if self.worker is None:
            self.worker = await asyncio.create_subprocess_exec(
                Path.home() / '.local/share/dictate/venv/bin/python', Path(__file__).with_name('hub_vad.py'),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        self.worker.stdin.write(struct.pack('>I', len(frames)) + frames)
        await self.worker.stdin.drain()
        return await self.worker.stdout.readexactly(len(frames) // FRAME)

    async def words(self, size):
        text = await asyncio.to_thread(decode, bytes(self.pending[:size])) if size else ''
        return ' '.join(filter(None, [self.prefix, text]))

    def drop(self, size):
        del self.pending[:size]
        self.cursor -= size
        if not self.prefix:
            self.committed = self.offset - len(self.pending)

    async def feed(self, pcm, finish):
        self.pending.extend(pcm)
        self.offset += len(pcm)
        finals = []
        end = len(self.pending) // FRAME * FRAME
        for speech in await self.decisions(self.pending[self.cursor:end]):
            self.cursor += FRAME
            if speech:
                self.quiet = 0
            elif self.quiet is not None:
                self.quiet += 1
            if self.quiet == PAUSE:
                finals.append(await self.words(self.cursor))
                self.prefix = ''
                self.drop(self.cursor)
                self.quiet = None
            elif self.quiet is None and self.cursor > SECOND:
                # Keep onset context even when VAD notices speech late.
                self.drop(FRAME)
            elif self.cursor >= 20 * SECOND:
                # Bound rolling decode cost without publishing mid-sentence.
                self.prefix = await self.words(self.cursor)
                self.drop(self.cursor)
        partial = ''
        if finish:
            # Give Silero a whole final frame and enough lookahead to notice a
            # short last word. Do not decode leftover silence after a pause.
            tail = self.pending[self.cursor:]
            if self.quiet is not None or (self.pending and any(await self.decisions(tail.ljust(4 * FRAME, b'\0')))):
                finals.append(await self.words(len(self.pending)))
            self.committed = self.offset
        elif self.quiet is not None:
            partial = await self.words(len(self.pending))
        return dict(finals=[s for s in finals if s], partial=partial, committed=self.committed)


async def shutdown(streams):
    for stream in streams.values():
        stream.close()
    await asyncio.gather(*(stream.worker.wait() for stream in streams.values() if stream.worker))
    streams.clear()


async def dictate(request, streams):
    if request.content_type != 'audio/pcm':
        raise web.HTTPUnsupportedMediaType()
    key = request.query['live']
    offset = int(request.query['offset'])
    finish = request.query.get('finish') == '1'
    pcm = bytearray()
    async for block in request.content.iter_chunked(SECOND):
        pcm.extend(block)
        if len(pcm) > SECOND:
            raise web.HTTPRequestEntityTooLarge(max_size=SECOND, actual_size=len(pcm))
    if offset < 0 or offset % 2 or len(pcm) % 2 or not (pcm or finish):
        raise web.HTTPBadRequest()
    stream = streams.get(key)
    if stream is None and request.query.get('start') == '1':
        streams[key] = stream = Stream(offset)
    if stream is None or stream.busy or stream.offset != offset:
        # A lost response or controller restart: replay from the last phone checkpoint.
        raise web.HTTPConflict()

    def close():
        streams.pop(key, None)
        stream.close()

    if stream.timer:
        stream.timer.cancel()
    stream.busy = True
    try:
        async with asyncio.timeout(12):
            result = await stream.feed(pcm, finish)
    except BaseException:
        close()
        raise
    stream.busy = False
    if finish:
        close()
        if stream.worker:
            await stream.worker.wait()
    else:
        stream.timer = asyncio.get_running_loop().call_later(30, close)
    return web.json_response(result, headers=HEADERS)
