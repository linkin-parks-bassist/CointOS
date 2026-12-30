"""Run with PYTHONPATH=. from the checkout. Synthetic file ASR only; no recipients."""
import asyncio
import json
import subprocess
import time
from types import SimpleNamespace

from cointos import chat, telegram_voice

sentences = [
    "Please leave the green folder on the kitchen table before lunch.",
    "Check CointOS on Strix Halo and restart the sherpa ONNX worker.",
    "Do not send the draft until I have reviewed the last paragraph.",
    "We should move the meeting to Friday morning because the train is late.",
]


def speak(text):
    wav = subprocess.check_output(["espeak-ng", "--stdout", "-v", "en-us", "-s", "155", text])
    return subprocess.check_output(["ffmpeg", "-loglevel", "error", "-i", "-", "-ar", "16000",
                                    "-ac", "1", "-f", "s16le", "-"], input=wav)


class Body:
    async def iter_chunked(self, n):
        for i in range(0, len(self.data), n):
            yield self.data[i:i+n]


query = telegram_voice._query_dictated


def timed(*args):
    start = time.perf_counter()
    result = query(*args)
    durations.append(time.perf_counter() - start)
    return result


async def main():
    telegram_voice._query_dictated = timed
    clips = [speak(s) for s in sentences]
    body = Body()
    for name, body.data in [*enumerate(clips), ("joined", bytes(22400).join(clips))]:
        for trial in range(3):
            durations.clear()
            start = time.perf_counter()
            response = await chat.dictate(SimpleNamespace(content_type="audio/pcm", content=body))
            elapsed = time.perf_counter() - start
            assert len(durations) == 1 and response.status == 200
            print(name, trial, round(len(body.data)/32000, 3), round(elapsed*1000, 1),
                  round(durations[0]*1000, 1), json.loads(response.body)["text"], flush=True)


durations = []
asyncio.run(main())
