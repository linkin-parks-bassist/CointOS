"""Instrument only the isolated fixture's helper. Verify raw bytes, not just WER."""
import os
import sys
from pathlib import Path
import human
import replay

assert 'DICTATE_AEC' not in os.environ
fixture = Path(os.environ['XDG_RUNTIME_DIR'])
assert fixture.name.startswith('tmp.') and (fixture/'wireplumber').is_dir()
probe = fixture/'sitecustomize.py'
probe.write_text('''
import os
import sys
if 'cointos.dictation_aec' in sys.orig_argv:
    import hashlib
    import atexit
    import select
    import subprocess
    real_spawn = subprocess.Popen
    real_read, real_write = os.read, os.write
    pending = bytearray()
    raw_hash, output_hash = hashlib.sha256(), hashlib.sha256()
    total = changed = 0
    raw_fd = None
    def spawn(cmd, *args, **kwargs):
        global raw_fd
        proc = real_spawn(cmd, *args, **kwargs)
        if any(str(x).endswith('.raw') for x in cmd):
            raw_fd = proc.stdout.fileno()
        return proc
    def read(fd, n):
        data = real_read(fd, n)
        if fd == raw_fd:
            pending.extend(data)
        return data
    def write(fd, data):
        global total, changed
        if fd == 1:
            original = pending[:len(data)]
            del pending[:len(data)]
            raw_hash.update(original)
            output_hash.update(data)
            total += len(data)
            changed += int(original != data)
        return real_write(fd, data)
    def finish():
        with open(os.environ['XDG_RUNTIME_DIR']+'/identity', 'w') as file:
            print(total, changed, raw_hash.hexdigest(), output_hash.hexdigest(), file=file)
    atexit.register(finish)
    subprocess.Popen = spawn
    os.read, os.write = read, write
''')
os.environ['PYTHONPATH'] = str(fixture)+':'+os.environ['PYTHONPATH']
cases = list(human.cases(sys.argv[1]))[:12]
replay.score(cases)
report = (fixture/'identity').read_text()
print('bytes, changed blocks, raw/output SHA256:', report)
size, changed, raw, out = report.split()
assert int(size) >= sum(len(x[1])*2 for x in cases)
assert int(changed)==0 and raw == out
