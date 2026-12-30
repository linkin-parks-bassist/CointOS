"""Synthetic handler replay. Run with PYTHONPATH=. in the CointOS venv."""
import asyncio
import hashlib
import json
import re
import subprocess
import time
from array import array
from pathlib import Path
from random import Random
from types import SimpleNamespace

from cointos import chat

ROOT = Path(__file__).resolve().parent
# Reuse the four original references and speech generator without invoking main().
source = (ROOT.parent / 'voice-realtime-investigation/probe.py').read_text()
original = {}
exec(source[:source.index('class Body:')], original)
extra = [
    'Stop.', 'Hold on.', 'Do not delete it.', 'Save the other file instead.',
    'Find the first available seat near the front.',
    'Show me the differences before you change anything.',
    'Please leave it running while I check the logs.',
    'Could you switch the microphone back to the headset?',
    'Send the invoice on Thursday but leave the amount blank for now.',
    'Do not turn off the heating until the living room is warm.',
    'Have we got enough milk for breakfast tomorrow morning?',
    'Fix the Python script and run the tests again.',
    'Restart CointOS after the worker finishes.',
    'Open the CointOS dashboard in Firefox.',
    'Check the GitHub pull request for the Android client.',
    'Switch the ONNX runtime to the CPU provider.',
    'Does the sherpa ONNX model support English punctuation?',
    'Compare Parakeet with Whisper on Strix Halo.',
    'Start the Docker container and watch the server logs.',
    'Show the JSON response from the local API.',
    'The coin toss decided which team would play first.',
    'Flip a coin to see who goes next.',
    'When you get back from the station please take the box upstairs and put it beside the window so I can unpack it in the morning.',
    'First open the settings and look for the microphone permission. If the switch is already on, leave it alone and tell me what the error message says.',
]


def clips():
    refs = original['sentences']
    audio = [original['speak'](s) for s in refs]
    for i, (s, pcm) in enumerate(zip(refs, audio)):
        yield str(i), s, pcm
    yield 'joined', ' '.join(refs), bytes(22400).join(audio)
    more = []
    for i, s in enumerate(extra):
        voice = ['en-us', 'en-gb', 'en-us+f3', 'en-sc'][i % 4]
        speed = [145, 172, 195][i % 3]
        wav = subprocess.check_output(['espeak-ng', '--stdout', '-v', voice, '-s', str(speed), s])
        pcm = subprocess.check_output(['ffmpeg', '-loglevel', 'error', '-i', '-', '-ar', '16000',
                                       '-ac', '1', '-f', 's16le', '-'], input=wav)
        data = array('h', pcm)
        if i % 2:
            for j in range(min(len(data), 2400)):
                data[j] = int(data[j] * (0.2 + j / 3000))
        if i % 5 == 2:
            rng = Random(i)
            data = array('h', (int(v * .85) + rng.randint(-90, 90) for v in data))
        more.append(bytes([0]) * [0, 3200, 12800][i % 3] + data.tobytes())
        yield f'new{i:02}', s, more[-1]
    yield 'long', ' '.join(extra), bytes(16000).join(more)
    yield 'quiet', '', bytes(64000)
    yield 'noise', '', array('h', Random(17).choices(range(-100,101), k=32000)).tobytes()


def words(s):
    return re.findall('[a-z0-9]+', s.lower())


def distance(a, b):
    row = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        prev, row = row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(prev[j]+1, row[-1]+1, prev[j-1]+(x != y)))
    return row[-1]


class Body:
    async def iter_chunked(self, n):
        for i in range(0, len(self.data), n):
            yield self.data[i:i+n]


async def main():
    body = Body()
    corpus = list(clips())
    for trial in range(3):
        for name, ref, body.data in corpus:
            start = time.perf_counter()
            response = await chat.dictate(SimpleNamespace(content_type='audio/pcm', content=body))
            ms = (time.perf_counter()-start)*1000
            assert response.status == 200, response.status
            text = json.loads(response.body)['text']
            print(json.dumps(dict(name=name, trial=trial, ref=ref, text=text,
                                  seconds=len(body.data)/32000, ms=round(ms, 2),
                                  sha256=hashlib.sha256(body.data).hexdigest(),
                                  errors=distance(words(ref), words(text)), n=len(words(ref)))), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
