"""Run only via ./isolated. Stereo playback carries simulated mic and far end."""
from pathlib import Path
import runpy
import signal as sig
import subprocess as sp
import sys
import threading
import time
import numpy as np
from scipy import signal
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dictation_echo import FS, PROMPTS, words, errors, say, unit, playback


def corpus(ppm):
    vocal = say('Across the valley bright balloons are rising. The crowd below is cheering.', 'en+m4', 159)
    for i, text in enumerate(PROMPTS):
        rng = np.random.default_rng(910+i)
        speech = say(text, ('en-us+f3', 'en-gb+m2', 'en-us+f2')[i%3], 140+i%4*10)
        clean = unit(np.pad(speech, (4800, 7200)))
        n = len(clean)
        clean += .02*rng.normal(size=n)
        ref = playback(n, rng, vocal if i%2 else np.zeros(1))
        h = .028*rng.normal(size=4800)*np.exp(-np.arange(4800)/800)
        h[[0, 73, 191, 466, 1023]] = [1, -.43, .31, .2, -.12]
        delay = int(rng.integers(320, 4801))
        echo = signal.fftconvolve(signal.lfilter([.6, .4], [1], ref), h)[:n]
        echo = np.pad(echo[:-delay], (delay, 0))
        ser = (0, -6, 6)[(i//2)%3]
        idx = np.arange(n)
        mic = clean + unit(np.interp(idx*(1+ppm/1e6), idx, echo))*10**(-ser/20)
        yield text, clean, mic, ref


def drain(proc, data, times):
    while chunk := proc.stdout.read1(8192):
        data.extend(chunk)
        times.append((len(data)//2, time.monotonic()))


def capture(samples):
    assert 'dictate.fixture.mic:capture_FL' in sp.check_output(['pw-link','-o'], text=True)
    daemon = runpy.run_path(str(Path.home()/'.local/bin/dictated'))
    start = time.monotonic()
    aec = daemon['recorder']('voice-toggle')
    assert 'cointos.dictation_aec' in aec.args
    raw = sp.Popen(['stdbuf','-o0','pw-record','--rate','16000','--channels','1','--format','s16',
                    '--latency','5ms','--target','dictate.fixture.mic','-'], stdout=sp.PIPE)
    buffers, stamps, threads = [], [], []
    for proc in (raw, aec):
        buffers.append(bytearray())
        stamps.append([])
        t = threading.Thread(target=drain, args=(proc, buffers[-1], stamps[-1]))
        t.start()
        threads.append(t)
    try:
        time.sleep(.8)
        with sp.Popen(['pw-play','--rate','16000','--channels','2','--format','s16','--target','0','-'], stdin=sp.PIPE) as player:
            time.sleep(.2)
            for ch, dest in [('FL','mic:input'), ('FR','speaker:playback')]:
                for side in ('FL','FR'):
                    sp.check_call(['pw-link', 'pw-play:output_'+ch, 'dictate.fixture.'+dest+'_'+side])
            links = sp.check_output(['pw-link','-l'], text=True)
            print(links, flush=True)
            assert f'dictate.aec.{aec.pid}:capture_MONO' in links
            assert max(abs(samples.ravel())) < 20.48
            player.communicate((np.pad(samples, ((FS,FS),(0,0)))*1600).astype('<i2').tobytes(), timeout=10+len(samples)/FS)
            assert player.returncode == 0
        time.sleep(.25)
        assert f'dictate.aec.{aec.pid}:capture_MONO' in sp.check_output(['pw-link','-l'], text=True)
    finally:
        for proc, thread in zip((raw, aec), threads):
            proc.send_signal(sig.SIGINT)
            proc.wait(2)
            thread.join()
        time.sleep(.2)
        assert 'dictate.aec.' not in sp.check_output(['pw-link','-o'], text=True)
    print('first drain ms from sequential launches (not startup delta)',[(s[0][1]-start)*1000 for s in stamps])
    return daemon['Engine'](), [np.frombuffer(b, '<i2').astype(np.float32)/32768 for b in buffers], stamps


def score(cases):
    clean, mic, ref = [np.concatenate(column) for column in list(zip(*cases))[1:]]
    engine, streams, stamps = capture(np.column_stack((mic, ref)))
    offsets = [signal.correlate(x, target, mode='valid', method='fft').argmax() for x,target in zip(streams,(mic,clean))]
    print('offsets',offsets)
    delays = []
    stamps = [np.array(s) for s in stamps]
    for pos in range(0,len(mic),FS//10):
        times = [s[np.searchsorted(s[:,0],pos+off)][1] for s,off in zip(stamps,offsets)]
        delays.append(1000*(times[1]-times[0]))
    print('relative packet arrival ms median/p95',np.percentile(delays,[50,95]))
    for i,(text, speech, _, _) in enumerate(cases):
        if i%12==0:
            counts = np.zeros((2,3),int)
        n = len(speech)
        clips = [x[off:off+n] for x,off in zip(streams,offsets)]
        results = [engine.transcribe_long(x) for x in clips]
        scores = [len(words(text))]+[errors(words(text),words(r)) for r in results]
        print(i, scores, text, *results, sep=' | ',flush=True)
        counts[i%2] += scores
        offsets = [off+n for off in offsets]
        if i%12==11:
            print('words/raw/filtered by even and odd clip',counts, 'total',counts.sum(axis=0))


if __name__ == '__main__':
    score(list(corpus(0))+list(corpus(80)))
