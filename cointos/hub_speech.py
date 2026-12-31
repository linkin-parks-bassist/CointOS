"""Paired incremental dictation. The phone owns uncommitted audio and all publication."""
import asyncio
from collections import deque
from hashlib import sha256
from pathlib import Path
import struct
import tempfile
from time import monotonic
from uuid import UUID
import wave

from aiohttp import web

from .chat import HEADERS
from .local_asr import transcribe_audio

FRAME = 1024  # 512 mono PCM16 samples, 32 ms
PAUSE = 37  # plus Silero's 100 ms hangover
SECOND = 32000
SPLIT_BYTES = 8 * SECOND  # bound rolling preview decode cost to <= 8 s of audio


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
    def __init__(self, offset, tag='test'):
        self.tag = tag
        self.offset = self.committed = offset
        self.pending = bytearray()
        self.cursor = 0
        self.quiet = None
        self.prefix = ''
        self.worker = self.timer = None
        self.lock = asyncio.Lock()
        self.replies = {}
        self.finished = False
        self.boundaries = deque()
        self.preview = self.decoder = None
        self._preview_dirty = False
        self.partial = ''
        self.finals = []
        self.failed = False

    def close(self):
        if self.timer:
            self.timer.cancel()
        if self.decoder:
            self.decoder.cancel()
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

    def boundary(self, size, kind):
        self.preview = None
        self._preview_dirty = False
        end = self.offset - len(self.pending) + size
        self.boundaries.append((kind, bytes(self.pending[:size]), end, self.chunk))
        del self.pending[:size]
        self.cursor -= size

    async def drain(self):
        # A single consumer preserves phrase order. Only the most recent
        # preview waits behind a running decode, never ahead of a boundary.
        while self.boundaries or self.preview:
            if self.boundaries:
                kind, data, end, chunk = self.boundaries.popleft()
            else:
                kind, data, end, chunk = self.preview
                self.preview = None
            started = monotonic()
            try:
                text = await asyncio.to_thread(decode, data) if data else ''
            except Exception:
                if kind != 'preview':
                    self.failed = True
                    return
                continue
            finally:
                if data:
                    print(f'hub_speech live={self.tag} offset={chunk} kind={kind} '
                          f'decode_ms={(monotonic()-started)*1000:.2f}', flush=True)
            words = ' '.join(filter(None, (self.prefix, text)))
            if kind == 'preview':
                if not self.boundaries:
                    self.partial = words
            elif kind == 'split':
                self.prefix = self.partial = words
            else:
                if words:
                    self.finals.append(words)
                self.prefix = self.partial = ''
                self.committed = end

    async def feed(self, pcm, finish, replay=0):
        self.chunk = self.offset
        started = monotonic()
        self.pending.extend(pcm)
        self.offset += len(pcm)
        end = len(self.pending) // FRAME * FRAME
        for speech in await self.decisions(self.pending[self.cursor:end]):
            self.cursor += FRAME
            if speech:
                self.quiet = 0
                self._preview_dirty = True
            elif self.quiet is not None:
                self.quiet += 1
            if self.quiet == PAUSE:
                self.boundary(self.cursor, 'final')
                self.quiet = None
            elif self.quiet is None and self.cursor > SECOND:
                # Keep onset context even when VAD notices speech late.
                del self.pending[:FRAME]
                self.cursor -= FRAME
            elif self.cursor >= SPLIT_BYTES:
                # Bound rolling decode cost without publishing mid-sentence.
                self.boundary(self.cursor, 'split')
        if finish:
            # Give Silero a whole final frame and enough lookahead to notice a
            # short last word. Do not decode leftover silence after a pause.
            tail = self.pending[self.cursor:]
            if self.quiet is not None or (self.pending and any(await self.decisions(tail.ljust(4 * FRAME, b'\0')))):
                self.boundary(len(self.pending), 'final')
            self.preview = None
            self._preview_dirty = False
        elif self.quiet is not None and not replay and self.pending and self._preview_dirty:
            self.preview = ('preview', bytes(self.pending), self.offset, self.chunk)
            self._preview_dirty = False
        print(f'hub_speech live={self.tag} offset={self.chunk} bytes={len(pcm)} replay={replay} '
              f'vad_ms={(monotonic()-started)*1000:.2f}', flush=True)
        if not self.failed and (self.boundaries or self.preview) and (self.decoder is None or self.decoder.done()):
            self.decoder = asyncio.create_task(self.drain())
        if finish:
            if self.decoder:
                await self.decoder
            self.committed = self.offset
        if self.failed:
            raise web.HTTPServiceUnavailable()
        # Advance past discarded silence only once preceding finals are ready.
        if self.quiet is None and (not self.decoder or self.decoder.done()):
            self.committed = max(self.committed, self.offset - len(self.pending))
        finals, self.finals = self.finals, []
        return dict(finals=finals, partial=self.partial, committed=self.committed, received=self.offset)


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
    replay = int(request.query.get('replay', 0))
    pcm = bytearray()
    async for block in request.content.iter_chunked(SECOND):
        pcm.extend(block)
        if len(pcm) > SECOND:
            raise web.HTTPRequestEntityTooLarge(max_size=SECOND, actual_size=len(pcm))
    if offset < 0 or offset % 2 or len(pcm) % 2 or not (pcm or finish) or not 0 <= replay <= len(pcm):
        raise web.HTTPBadRequest()
    stream = streams.get(key)
    if stream is None and request.query.get('start') == '1':
        try:
            tag = UUID(key).hex[:8]
        except ValueError:
            tag = 'legacy'
        streams[key] = stream = Stream(offset, tag)
    if stream is None:
        raise web.HTTPGone()

    def close():
        streams.pop(key, None)
        stream.close()

    identity = (finish, sha256(pcm).digest())
    async with stream.lock:
        if streams.get(key) is not stream:
            raise web.HTTPGone()
        if cached := stream.replies.get(offset):
            if cached[0] != identity:
                raise web.HTTPConflict()
            print(f'hub_speech live={stream.tag} offset={offset} cached=1 vad_ms=0 decode_ms=0', flush=True)
            return web.json_response(cached[1], headers=HEADERS)
        if stream.finished or stream.offset != offset:
            raise web.HTTPConflict()
        if stream.timer:
            stream.timer.cancel()
        try:
            async with asyncio.timeout(145 if finish else 12):
                result = await stream.feed(pcm, finish, replay)
                if finish:
                    stream.finished = True
                    stream.close()
                    if stream.worker:
                        await stream.worker.wait()
        except BaseException:
            close()
            raise
        # The sender has one outstanding POST. Keep recent replies, including
        # finish, without retaining a whole recording's worth of previews.
        stream.replies[offset] = (identity, result)
        if len(stream.replies) > 8:
            del stream.replies[next(iter(stream.replies))]
        stream.timer = asyncio.get_running_loop().call_later(30, close)
        return web.json_response(result, headers=HEADERS)
