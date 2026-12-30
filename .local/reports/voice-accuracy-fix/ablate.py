"""Check boundary-only output using the installed decoder and original cleanup."""
import hashlib
import json
from pathlib import Path
import runpy
import sys

import numpy as np
from cointos.dictation_file import windows

module = runpy.run_path(str(Path.home() / '.local/bin/dictated'))
engine = module['Engine']()
for line in Path(__file__).with_name('before.jsonl').read_text().splitlines():
    item = json.loads(line)
    if item['trial']:
        continue
    raw = (Path(sys.argv[1]) / (item['name'] + '.pcm')).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == item['sha256']
    pcm = np.frombuffer(raw, dtype='<i2').astype('float32') / 32768
    parts = [engine.transcribe(chunk) for chunk in windows(pcm, 16000)]
    print(item['name'], module['clean'](' '.join(parts)), flush=True)
