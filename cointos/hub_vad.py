"""Silero frame decisions in the desktop dictation venv. No microphone or ASR model here."""
from pathlib import Path
import struct
import sys


def main():
    import numpy as np
    import sherpa_onnx

    config = sherpa_onnx.VadModelConfig()
    config.sample_rate = 16000
    vad = config.silero_vad
    vad.model = str(Path.home() / '.local/share/dictate/models/silero_vad.onnx')
    vad.threshold = .35
    vad.min_speech_duration = .064
    vad.min_silence_duration = .1
    vad.max_speech_duration = 25
    vad.window_size = 512
    detector = sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=60)
    source, sink = sys.stdin.buffer, sys.stdout.buffer
    while header := source.read(4):
        size, = struct.unpack('>I', header)
        samples = np.frombuffer(source.read(size), dtype='<i2').astype(np.float32) / 32768
        for start in range(0, len(samples), 512):
            detector.accept_waveform(samples[start:start + 512])
            sink.write(bytes([detector.is_speech_detected()]))
            while not detector.empty():
                detector.pop()
        sink.flush()


if __name__ == '__main__':
    main()
