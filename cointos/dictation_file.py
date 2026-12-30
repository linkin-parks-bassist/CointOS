"""Offline Parakeet file decoding. Keep capture and live endpointing separate."""
import re


# Match distinctive split spellings, never ordinary "coin toss" or "coin to see".
_COIN = re.compile(r'\bcoin to ?s\b', re.I)
_ONNX = re.compile(r'\b(?:onks|onx)\b(?= (?:runtime|model|export|decoder)\b)', re.I)
_SHERPA = re.compile(r'\bsher[bp]unks\b(?= (?:worker|model|runtime|decoder)\b)', re.I)


def windows(samples, rate):
    """Partition long PCM at a quiet interval without trimming either edge."""
    limit = 25 * rate  # existing Parakeet phrase budget, not a recording limit
    while len(samples) > limit:
        import numpy as np

        # Seek a pause in the last nine seconds of the window. Average over
        # 320 ms so a single zero crossing can't beat a genuine pause.
        start = 16 * rate
        frame = rate // 50
        frames = samples[start:limit].reshape(-1, frame)
        power = np.mean(frames * frames, axis=1)
        energy = np.convolve(power, np.ones(16), mode='valid')
        cut = start + (int(energy.argmin()) + 8) * frame
        yield samples[:cut]
        samples = samples[cut:]
    if len(samples):
        yield samples


def transcribe_file(samples, rate, decode):
    parts = (decode(chunk).strip() for chunk in windows(samples, rate))
    text = ' '.join(part for part in parts if part)
    text = _COIN.sub('CointOS', text)
    text = _ONNX.sub('ONNX', text)
    return _SHERPA.sub('sherpa ONNX', text)
