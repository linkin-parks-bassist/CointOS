"""Run in the local dictate venv; instantiate only Engine, never Daemon."""
from pathlib import Path
import runpy
import subprocess
import numpy as np

module = runpy.run_path(str(Path.home() / ".local/bin/dictated"))
engine = module["Engine"]()
for text in (
    "Check CointOS on Strix Halo and restart the sherpa ONNX worker.",
    "Do not send the draft until I have reviewed the last paragraph.",
):
    wav = subprocess.check_output(["espeak-ng", "--stdout", "-v", "en-us", "-s", "155", text])
    pcm = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-i", "-", "-ar", "16000",
                                   "-ac", "1", "-f", "s16le", "-"], input=wav)
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768
    for pad in (0, 6400):
        samples = np.pad(x, (pad, 0))
        print(pad, "whole:", engine.transcribe(samples))
        print(pad, "file before cleanup:", engine.transcribe_long(samples))
