"""Exercise the installed daemon's recorder without sending or typing anything."""
import os
from pathlib import Path
import runpy
import select
import signal
import subprocess as sp
import time
import threading
import numpy as np
from cointos.dictation_aec import graph

recorder = runpy.run_path(str(Path.home()/'.local/bin/dictated'))['recorder']
initial, _ = graph()
assert [p[0] for p in initial] == ['dictate.fixture.mic', 'dictate.fixture.speaker']


def check_clean():
    time.sleep(.07)
    assert 'dictate.aec.' not in sp.check_output(['pw-link','-io'], text=True)
    assert 'dictate:' not in sp.check_output(['pw-link','-io'], text=True)


def start(enabled, mode):
    if enabled:
        os.environ.pop("DICTATE_AEC", None)
    else:
        os.environ["DICTATE_AEC"] = "0"
    before = time.monotonic()
    p = recorder(mode)
    assert select.select([p.stdout],[],[],2)[0] and p.stdout.read1(8192)
    return p, (time.monotonic()-before)*1000


def stop(p, hard=False):
    p.send_signal(signal.SIGKILL if hard else signal.SIGINT)
    p.communicate(timeout=2)
    check_clean()


# Hide the module host without hiding pw-record. Test only inside the fixture.
old_path = os.environ['PATH']
bin_dir = Path(os.environ['XDG_RUNTIME_DIR'])/'bin'
bin_dir.mkdir()
for tool in ('pw-record', 'pw-dump', 'stdbuf'):
    (bin_dir/tool).symlink_to(Path('/usr/bin')/tool)
os.environ['PATH'] = str(bin_dir)
p, _ = start(1, 'voice-hold')
os.environ['PATH'] = old_path
assert ('dictate.fixture.mic', 'dictate') in graph()[1]
stop(p)
print('missing pw-cli: raw capture OK')

for mode, n in [('voice-hold',20),('toggle',3)]:
    timings = []
    for i in range(n):
        pair = []
        for enabled in (0,1):
            p, ms = start(enabled, mode)
            pair.append(ms)
            current, links = graph()
            assert current == initial
            src = f'dictate.aec.{p.pid}' if enabled else 'dictate.fixture.mic'
            assert (src,'dictate') in links
            stop(p, hard=i%2)
            assert graph()[0] == initial
        timings.append(pair)
    print(mode, 'first PCM raw/AEC ms',np.round(timings,2))
    print('paired startup delta median/p95',np.percentile(np.diff(timings),[50,95]))

# Daemon request threads exit immediately after launch. Their recorder must survive.
started = []
t = threading.Thread(target=lambda: started.append(start(1, 'voice-toggle')))
t.start()
t.join(3)
p, _ = started[0]
# Keep draining just as the session worker does; a full pipe blocks output.
reader = threading.Thread(target=lambda: p.stdout.read(), daemon=True)
reader.start()
time.sleep(.7)
assert (f'dictate.aec.{p.pid}', 'dictate') in graph(active=True)[1]
# Remove the monitored output mid-recording; the helper must exec raw pw-record.
sink_id = sp.check_output(['wpctl','inspect','@DEFAULT_AUDIO_SINK@'],text=True).split(',')[0].split()[1]
sp.check_call(['pw-cli','destroy',sink_id])
time.sleep(1)
assert 'dictate.aec.' not in sp.check_output(['pw-link','-io'],text=True)
assert 'dictate:input_FL' in sp.check_output(['pw-link','-l'],text=True)
assert p.poll() is None
p.send_signal(signal.SIGINT)
p.wait(2)
reader.join(2)
assert not reader.is_alive()
check_clean()
p, _ = start(1, 'hold')
assert 'dictate.aec.' not in sp.check_output(['pw-link','-io'],text=True)
stop(p)
print('default preservation, teardown, SIGKILL, sink loss, missing sink OK')
