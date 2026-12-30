"""Estimate send to notification_enqueue, correcting for the emulator clock."""
import json
import re
from pathlib import Path

for name, count in [('direct', 4), ('ej', 4), ('before', 3), ('after', 4)]:
    log = Path(name + '.log').read_text()
    sent = []
    lines = log.splitlines()
    for index, line in enumerate(lines):
        if line.startswith('{'):
            # Each send is preceded by host date and guest date. The adb
            # round trip makes the offset approximate, not millisecond data.
            offset = float(lines[index-2]) - float(lines[index-1])
            sent.append(json.loads(line)['at'] - offset)
    events = re.findall(r'([0-9]+\.[0-9]+)\s+\d+\s+\d+\s+I notification_enqueue: .*org.cointos.hub,31,probe(\d+),', log)
    assert len(events) == len(sent) == count, (name, events, sent)
    assert 'cold' in lines and lines.count('IDLE') >= 2
    wake = float(re.search(r'([0-9]+\.[0-9]+)\s+\d+\s+\d+\s+I device_idle: \[0,screen\]', log)[1])
    for i, (time, tag) in enumerate(events, 1):
        assert int(tag) == i and f'inbox.seq=Long ({i})' in log
        print(name, i, 'delay_s', round(float(time) - sent[i-1], 1), 'relative_to_wake_s', round(float(time) - wake, 1))
    idle_index = 2 if name in ('before', 'after') else 3
    assert (float(events[idle_index][0]) < wake) == (name in ('ej', 'after'))
    if name == 'after':
        assert float(events[-1][0]) > wake
        assert 'START: #u0a193/1206' in log or re.search(r'START: #\S+/1206', log)
