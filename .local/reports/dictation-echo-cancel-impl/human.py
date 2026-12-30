"""Paired human LibriSpeech trial. Requires soundfile, DuckDB and local parquet."""
import io
import sys
import hashlib
from pathlib import Path
import soundfile as sf
import duckdb
import numpy as np
import replay
from replay import FS, signal, unit


def cases(path):
    assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == '4e69a06fa5edc90921e5e7e39a7084881f8b3ed9c805c574f4f39c6fde27c603'
    rows = duckdb.execute('select text,audio.bytes from read_parquet(?) order by id limit 24',[path]).fetchall()
    def read(blob):
        x, sr = sf.read(io.BytesIO(blob))
        assert sr == FS
        return unit(x)
    rng = np.random.default_rng(99)
    h = .028*rng.normal(size=4800)*np.exp(-np.arange(4800)/800)
    h[[0, 73, 191, 466, 1023]] = [1, -.43, .31, .2, -.12]
    for condition in ['quiet','speech']:
        for i,(text,b) in enumerate(rows[:12]):
            clean = np.pad(read(b), (4800,7200))
            ref = np.zeros_like(clean)
            if condition == 'speech':
                ref = np.resize(read(rows[12+i][1]),len(clean))
            echo = signal.fftconvolve(signal.lfilter([.6,.4],[1],ref),h)[:len(clean)]
            echo = np.pad(echo[:-800], (800,0))
            yield text, clean, clean+unit(echo)*10**(-(0,-6,6)[i%3]/20), ref


if __name__ == '__main__':
    replay.score(list(cases(sys.argv[1])))
