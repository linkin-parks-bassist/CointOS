"""Decode synthetic raw PCM in a fresh Engine without recording or sending."""
import runpy
import sys
from pathlib import Path
import numpy as np

module = runpy.run_path(sys.argv[1])
engine = module['Engine']()
for clip in sorted(Path(sys.argv[2]).glob('*.pcm')):
    x = np.frombuffer(clip.read_bytes(), dtype='<i2').astype('float32') / 32768
    if clip.stem == '2':
        vad = engine.vad(.5)
        for i in range(0, len(x), 512):
            vad.accept_waveform(x[i:i+512])
        vad.flush()
        seg = vad.front
        a = max(0, seg.start-3200)
        b = min(len(x), seg.start+len(seg.samples)+3200)
        print('Old slice:', a, b, 'of', len(x), engine.transcribe(x[a:b]))
    print(clip.stem, engine.transcribe_long(x), flush=True)
