"""Session-local PipeWire WebRTC capture for the desktop dictated recorder."""
import ctypes
import json
import os
import select
import signal
import subprocess as sp
import sys
import time
from contextlib import contextmanager


def graph(*, active=False):
    # PipeWire 1.0.5 can append a second JSON update when a player exits
    # during the snapshot, and a snapshot can transiently contain an object
    # without its usual fields. The first complete, well-formed document is
    # used; truncated or malformed snapshots are retried.
    decoder = json.JSONDecoder()
    objects = None
    for attempt in range(6):
        try:
            text = sp.check_output(['pw-dump'], timeout=.7).decode('utf-8', 'replace').lstrip()
            candidate = decoder.raw_decode(text)[0]
            if isinstance(candidate, list) and all(
                    isinstance(o, dict) and 'type' in o for o in candidate):
                objects = candidate
                break
        except json.JSONDecodeError:
            pass
        if attempt == 5:
            raise ValueError('pw-dump did not return a complete snapshot')
        time.sleep(.02)
    defaults = {m['key']: m['value']['name'] for obj in objects
                if obj.get('props', {}).get('metadata.name') == 'default'
                for m in obj.get('metadata', []) if m['key'] in
                ('default.audio.source', 'default.audio.sink')}
    nodes = {obj['id']: obj['info']['props'] for obj in objects
             if obj.get('type') == 'PipeWire:Interface:Node'}
    names = {i: p.get('node.name') for i, p in nodes.items()}
    links = {(names.get(obj['info'].get('output-node-id')), names.get(obj['info'].get('input-node-id')))
             for obj in objects if obj.get('type') == 'PipeWire:Interface:Link'
             and (obj['info'].get('state') == 'active'
                  or (not active and obj['info'].get('state') == 'paused'))}
    route = []
    for kind in ('source', 'sink'):
        name = defaults['default.audio.' + kind]
        props, = [p for i, p in nodes.items() if names[i] == name]
        # An effects bus or wireless relay need not represent the audible mix.
        if props.get('device.api') != 'alsa':
            raise ValueError('default ' + kind + ' is not a physical ALSA node')
        route.append((name, int(props['object.serial'])))
    return route, links


@contextmanager
def child(command, **kwargs):
    # Only this single-threaded helper forks. Failed focus resolution can SIGKILL
    # it, in which case the kernel must also close the mic and local module.
    parent = os.getpid()
    libc = ctypes.CDLL(None)

    def bind_lifetime():
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != parent:
            os._exit(1)

    with sp.Popen(command, preexec_fn=bind_lifetime, **kwargs) as proc:
        try:
            yield proc
        finally:
            proc.kill()


ZERO_BLOCK = b'\x00' * 320
ZERO_WEDGE_BLOCKS = 40  # 400 ms of exact 0x0000 samples (impossible on an unmuted live ADC)


class DigitalSilenceWedge(Exception):
    """Raised when the capture stream wedges to continuous exact digital zeros."""


def forward(raw, reference, processed, check, *, detect_wedge=True, output_fd=1):
    """Clock 10 ms blocks from the three clients on the same PipeWire graph."""
    # Keep both monitor channels: antiphase playback must not count as silence.
    sizes = (320, 3840, 320)  # 16 kHz mono s16, 48 kHz stereo float32, s16
    streams = [p.stdout for p in (raw, reference, processed)]
    pending = [bytearray() for _ in streams]
    next_check = time.monotonic() + .5
    raw_zeros = 0
    proc_zeros = 0
    while True:
        if time.monotonic() >= next_check:
            if not check():
                raise RuntimeError('recording route disconnected')
            next_check = time.monotonic() + .5
        waiting = [s for s, b, n in zip(streams, pending, sizes) if len(b) < n]
        if waiting:
            readable, _, _ = select.select(waiting, [], [], .5)
            if not readable:
                raise RuntimeError('capture stalled')
            for stream in readable:
                data = os.read(stream.fileno(), 8192)
                if not data:
                    raise RuntimeError('capture ended')
                pending[streams.index(stream)].extend(data)
            continue
        raw_is_zero = pending[0][:sizes[0]] == ZERO_BLOCK
        proc_is_zero = pending[2][:sizes[2]] == ZERO_BLOCK
        raw_zeros = (raw_zeros + 1) if raw_is_zero else 0
        proc_zeros = (proc_zeros + 1) if proc_is_zero else 0
        if detect_wedge and raw_zeros >= ZERO_WEDGE_BLOCKS:
            raise DigitalSilenceWedge('mic stream wedged to digital silence')
        # WebRTC's internal filters are not an identity even with zero reference.
        # Do not rescale, crossfade or quantize the original mic in that case.
        with memoryview(pending[1]) as ref_mv:
            ref_active = any(ref_mv[:sizes[1]].cast('f'))
        if ref_active and not (proc_zeros >= ZERO_WEDGE_BLOCKS and not raw_is_zero):
            block = pending[2]
        else:
            block = pending[0]
        try:
            os.write(output_fd, block[:sizes[0]])
        except BrokenPipeError:
            return  # The session disappeared; do not open a replacement mic.
        for buf, size in zip(pending, sizes):
            del buf[:size]


def filtered(command, *, attempt=0, detect_wedge=True):
    route, _ = graph()
    (mic, mic_id), (sink, sink_id) = route
    name = f'dictate.aec.{os.getpid()}' if attempt == 0 else f'dictate.aec.{os.getpid()}.{attempt}'
    args = f'''{{ library.name=aec/libspa-aec-webrtc monitor.mode=true
        audio.rate=48000 audio.channels=1 audio.position=[ MONO ]
        aec.args={{ webrtc.noise_suppression=false }}
        capture.props={{ target.object={mic_id} node.name={name}.mic node.dont-reconnect=true }}
        sink.props={{ target.object={sink_id} node.name={name}.ref node.dont-reconnect=true }}
        source.props={{ node.name={name} priority.session=-1000 }} }}'''
    required = {(mic, name + '.mic'), (sink, name + '.ref')}
    with child(['pw-cli', '-m', 'load-module', 'libpipewire-module-echo-cancel', args],
               stdout=sp.DEVNULL) as module:
        def check():
            current, links = graph(active=(name, 'dictate') in required)
            if current != route or module.poll() is not None:
                raise RuntimeError('default route changed or module exited')
            return required <= links

        def ready():
            deadline = time.monotonic() + .6
            while not check():
                if time.monotonic() >= deadline:
                    raise RuntimeError('missing PipeWire link')
                time.sleep(.015)

        ready()
        required.update({(name, 'dictate'), (mic, name + '.raw'), (sink, name + '.monitor')})
        # Unbuffer all internal streams, including keyboard dictation. Only the
        # final selected PCM goes to dictated; none of the streams go to disk.
        record = ['stdbuf', '-o0', *command[command.index('pw-record'):-1]]
        raw = [f'node.name={name}.raw' if x == 'node.name=dictate' else x for x in record]
        monitor = ['stdbuf', '-o0', 'pw-record', '--rate', '48000', '--channels', '2',
                   '--format', 'f32', '--latency', '5ms', '-P', 'stream.capture.sink=true',
                   '-P', f'node.name={name}.monitor', '--target', str(sink_id), '-']
        with (child([*raw, '--target', str(mic_id), '-'], stdout=sp.PIPE) as direct,
              child(monitor, stdout=sp.PIPE) as reference,
              child([*record, '--target', name, '-'], stdout=sp.PIPE) as recorder):
            ready()
            print('dictate: WebRTC capture active', file=sys.stderr, flush=True)
            forward(direct, reference, recorder, check, detect_wedge=detect_wedge)


def main(command):
    try:
        try:
            filtered(command, attempt=0, detect_wedge=True)
        except DigitalSilenceWedge as exc:
            print(f'dictate: {exc}; reconnecting WebRTC capture', file=sys.stderr, flush=True)
            filtered(command, attempt=1, detect_wedge=False)
    except (OSError, sp.SubprocessError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        print(f'dictate: WebRTC unavailable ({exc}); using raw capture', file=sys.stderr, flush=True)
        os.execvp(command[0], command)
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main(sys.argv[1:])
