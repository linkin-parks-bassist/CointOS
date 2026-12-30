"""Reproduce clients opening/closing on a stable route, including split JSON dumps."""
import os
from pathlib import Path
import runpy
import signal
import subprocess as sp
import time
from unittest.mock import patch
from cointos.dictation_aec import graph

route, _ = graph()
assert [x[0] for x in route]==['dictate.fixture.mic','dictate.fixture.speaker']
assert 'DICTATE_AEC' not in os.environ
snapshot = sp.check_output(['pw-dump'])
with patch('subprocess.check_output', side_effect=[snapshot+b'\n[]',snapshot]) as read:
    assert graph()[0]==route and read.call_count==2
print('retry on split dump OK')
recorder = runpy.run_path(str(Path.home()/'.local/bin/dictated'))['recorder']
proc = recorder('voice-hold')
try:
    for i in range(40):
        # Open a new client with digital silence and let it disconnect normally.
        player = sp.Popen(['pw-play','--target','dictate.fixture.speaker', '--rate','16000',
                           '--channels','1','--format','s16','--latency','5ms','-'],stdin=sp.PIPE)
        player.stdin.write(bytes(3200))
        player.stdin.close()
        while player.poll() is None:
            assert proc.stdout.read1(2048)
        assert player.returncode==0
    assert (f'dictate.aec.{proc.pid}','dictate') in graph(active=True)[1]
    print('WebRTC still active after 40 playback client start/stop cycles')
finally:
    proc.send_signal(signal.SIGINT)
    proc.communicate(timeout=2)
time.sleep(.15)
assert graph()[0]==route and 'dictate.aec.' not in sp.check_output(['pw-link','-io'],text=True)
