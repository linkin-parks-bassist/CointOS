"""Check 10 ms identity and switching with deliberately misaligned reads."""
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
import random
import struct
from cointos.dictation_aec import forward

rng = random.Random(313)
quiet = bytes(3840)
left = struct.pack('<ff', .2, 0.) + bytes(3832)
right = bytes(3832) + struct.pack('<ff', 0., -.1)
opposite = struct.pack('<ff', .5, -.5) * 480
negative_zero = struct.pack('<f', -0.) * 960
references = [quiet, negative_zero, left, quiet, right, opposite, quiet] * 100
raw = [rng.randbytes(320) for _ in references]
aec = [rng.randbytes(320) for _ in references]
expected = b''.join(r if ref in (quiet, negative_zero) else a for r,ref,a in zip(raw,references,aec))
inputs = [BytesIO(b''.join(blocks)) for blocks in (raw,references,aec)]
processes = [SimpleNamespace(stdout=SimpleNamespace(fileno=lambda i=i: i)) for i in range(3)]
out = BytesIO()
with (patch('select.select', side_effect=lambda streams,*args:(streams,[],[])),
      patch('os.read', side_effect=lambda fd,n: inputs[fd].read(rng.randint(1,n))),
      patch('os.write', side_effect=lambda fd,b: out.write(b))):
    try:
        forward(*processes, lambda: True)
    except RuntimeError as exc:
        assert str(exc)=='capture ended'
assert out.getvalue()==expected
print('700 blocks exactly matched: silence, signed zero, L, R, antiphase, transitions')
