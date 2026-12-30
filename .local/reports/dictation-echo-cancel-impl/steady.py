"""Fresh stationary room: 12 far-only clips then 12 mixed clips."""
import io
import sys
import duckdb
import numpy as np
import soundfile as sf
from replay import FS, signal, unit, score


def cases(path):
    rows = duckdb.execute('select text,audio.bytes from read_parquet(?) order by id limit 36 offset 24',[path]).fetchall()
    audio = [unit(sf.read(io.BytesIO(b))[0]) for _, b in rows]
    near = [np.pad(x,(4800,7200)) for x in audio[12:24]]
    far = [np.pad(x,(4800,7200)) for x in audio[:12]]
    clean = np.concatenate([np.zeros_like(x) for x in far]+near)
    ref = np.concatenate(far + [np.resize(np.concatenate(audio[24:]),sum(map(len,near)))])
    rng = np.random.default_rng(17)
    h = .028*rng.normal(size=4800)*np.exp(-np.arange(4800)/800)
    h[[0, 73, 191, 466, 1023]] = [1, -.43, .31, .2, -.12]
    echo = signal.fftconvolve(signal.lfilter([.6,.4],[1],ref),h)[:len(clean)]
    mic = clean + unit(np.pad(echo[:-384], (384,0))) + .02*rng.normal(size=len(clean))
    pos = 0
    for i, clip in enumerate(far+near):
        s = slice(pos,pos+len(clip))
        yield '' if i < 12 else rows[i][0], clean[s], mic[s], ref[s]
        pos += len(clip)


if __name__ == '__main__':
    score(list(cases(sys.argv[1])))
