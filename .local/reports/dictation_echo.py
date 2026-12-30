"""Synthetic double-talk experiment. No live devices, daemon requests or audio files."""
import io
import re
import runpy
import subprocess
import time
import wave
from pathlib import Path

import numpy as np
from scipy import signal, linalg

FS = 16000
PROMPTS = [
    "Please move the meeting to Thursday afternoon instead of Friday morning.",
    "The battery was nearly empty when the train arrived at the station.",
    "Do not publish the changes until the review is complete.",
    "Which of these reports contains the latest temperature readings?",
    "I left my keys beside the coffee machine in the kitchen.",
    "Compare the blue curve with the average from last week.",
    "Turn off the lights before you lock the back door.",
    "Send the revised schedule to everyone on the waiting list.",
    "We need a smaller box for the spare camera lenses.",
    "The first attempt failed because the network was unavailable.",
    "Can you check whether the printer has enough paper?",
    "After the storm we walked along the river to the bridge.",
]


def rms(x):
    return np.sqrt(np.mean(x*x))


def unit(x):
    return x / max(1e-12, rms(x))


def cancel(mic, ref):
    """Equal-duration mono arrays; positive lag means mic later. Return residual, lag."""
    if len(mic) != len(ref) or len(ref) < FS or not rms(ref) or not rms(mic):
        return mic, None
    # First differences reduce periodic bass dominance. Search both start orders.
    a, b = np.diff(mic), np.diff(ref)
    limit = FS // 2
    mid = len(b)-1
    cc = signal.correlate(a, b, method="fft")[mid-limit:mid+limit+1]
    peak = np.argmax(abs(cc))
    if abs(cc[peak]) < .08 * rms(a)*rms(b)*len(b):
        return mic, None
    lag = int(peak)-limit
    # Allow 4 ms before strongest arrival. Ridge FIR via stationary normal
    # equations (zero extension, including output tail against zero target).
    start = lag - 64
    x = np.roll(ref, start)
    if start > 0:
        x[:start] = 0
    elif start < 0:
        x[start:] = 0
    n = len(x)
    def corr(y):
        return signal.correlate(y, x, method="fft")[n-1:n-1+1600]
    r = corr(x)
    r[0] *= 1.02
    h = linalg.solve_toeplitz(r, corr(mic))
    return mic - signal.fftconvolve(x, h)[:n], lag


def say(text, voice, speed):
    wav = subprocess.check_output(["espeak-ng", "--stdout", "-v", voice, "-s", str(speed), text])
    with wave.open(io.BytesIO(wav)) as stream:
        assert stream.getsampwidth() == 2 and stream.getnchannels() == 1
        rate = stream.getframerate()
        data = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2")
    return unit(signal.resample_poly(data.astype(float), FS, rate))


def playback(n, rng, vocal):
    # Original plucked chords, moving bass, kicks and noise hats.
    t = np.arange(n)/FS
    music = np.zeros(n)
    for k, pos in enumerate(range(0, n, 3740)):
        u = t[:min(n-pos, 13000)]
        f = rng.choice([147, 175, 220, 262, 330])
        phrase = sum(np.sin(2*np.pi*f*q*u) for q in (1, 1.25, 1.5, 3))
        beat = np.sin(2*np.pi*(67*u-13*u*u))*np.exp(-13*u) if k%2 == 0 else 0
        music[pos:pos+len(u)] += (phrase*np.exp(-6*u) + 2*beat
                                  + rng.normal(size=len(u))*np.exp(-42*u))
    return unit(unit(music) + 1.4*np.resize(vocal, n))


def words(s):
    return re.findall("[a-z0-9]+", s.lower())


def errors(a, b):
    row = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        prev, row = row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(row[-1]+1, prev[j]+1, prev[j-1]+(x != y)))
    return row[-1]


def main():
    assert errors(words("one two three"), words("one four")) == 2
    test = np.random.default_rng(11).normal(size=2*FS)
    assert cancel(np.roll(test, -400), test)[1] == -400
    engine = runpy.run_path(str(Path.home()/".local/bin/dictated"))["Engine"]()
    def decode(x):
        assert max(abs(x)) < 20
        return engine.transcribe_long((x*1600).astype(np.int16).astype(np.float32)/32768)
    vocal = say("Across the valley bright balloons are rising. The crowd below is cheering.", "en+m4", 159)
    counts = {}
    duration = 0
    for i, text in enumerate(PROMPTS):
        rng = np.random.default_rng(910+i)
        speech = say(text, ("en-us+f3", "en-gb+m2", "en-us+f2")[i%3], 140+i%4*10)
        clean = unit(np.pad(speech, (4800, 7200)))
        n = len(clean)
        duration += n/FS
        clean += .02*rng.normal(size=n)
        ref = playback(n, rng, vocal if i%2 else np.zeros(1))
        h = .028*rng.normal(size=4800)*np.exp(-np.arange(4800)/800)
        h[[0, 73, 191, 466, 1023]] = [1, -.43, .31, .2, -.12]
        delay = int(rng.integers(320, 4801))
        echo = signal.fftconvolve(signal.lfilter([.6, .4], [1], ref), h)[:n]
        echo = np.pad(echo[:-delay], (delay, 0))
        ser = (0, -6, 6)[(i//2)%3]
        def mix(e):
            return clean + unit(e)*10**(-ser/20)
        for case, ppm in [("fixed", 0), ("drift", 80)]:
            idx = np.arange(n)
            mic = mix(np.interp(idx*(1+ppm/1e6), idx, echo))
            t = time.perf_counter()
            out, lag = cancel(mic, ref)
            ms = (time.perf_counter()-t)*1000
            assert cancel(clean, np.zeros(n))[1] is None
            assert cancel(clean, rng.normal(size=n))[1] is None
            keys = (case, "vocal" if i%2 else "instrumental")
            stats = counts.setdefault(keys, np.zeros(8))
            # Common gain, signed PCM16 round trip as in file decoding.
            target = words(text)
            scores = [errors(target, words(decode(x))) for x in (clean, mic, out)]
            improvement = 20*np.log10(rms(mic-clean)/rms(out-clean))
            stats += [len(target), *scores, improvement, ms, lag is None, 1]
            print(i, keys, ser, delay, lag, scores, round(improvement, 2), round(ms, 2))
        alone = unit(echo) + .02*rng.normal(size=n)
        print("no talker: raw/out words", len(words(decode(alone))),
              len(words(decode(cancel(alone, ref)[0]))))
    print("seconds per condition", duration)
    for key, stats in counts.items():
        print(key, "words, clean/raw/out edits, sum dB, sum ms, bypasses, clips", stats)


if __name__ == "__main__":
    main()
