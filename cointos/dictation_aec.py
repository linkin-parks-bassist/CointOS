"""Session-local PipeWire WebRTC capture for the desktop dictated recorder."""
import ctypes
import json
import os
import signal
import subprocess as sp
import sys
import time
from contextlib import contextmanager


def graph(*, active=False):
    objects = json.loads(sp.check_output(['pw-dump'], timeout=.7))
    defaults = {m['key']: m['value']['name'] for obj in objects
                if obj.get('props', {}).get('metadata.name') == 'default'
                for m in obj.get('metadata', []) if m['key'] in
                ('default.audio.source', 'default.audio.sink')}
    nodes = {obj['id']: obj['info']['props'] for obj in objects
             if obj['type'] == 'PipeWire:Interface:Node'}
    names = {i: p.get('node.name') for i, p in nodes.items()}
    links = {(names.get(obj['info']['output-node-id']), names.get(obj['info']['input-node-id']))
             for obj in objects if obj['type'] == 'PipeWire:Interface:Link'
             and (obj['info']['state'] == 'active' or (not active and obj['info']['state'] == 'paused'))}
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


def filtered(command):
    route, _ = graph()
    (mic, mic_id), (sink, sink_id) = route
    name = f'dictate.aec.{os.getpid()}'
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
        required.add((name, 'dictate'))
        with child([*command[:-1], '--target', name, '-']) as recorder:
            ready()
            print('dictate: WebRTC capture active', file=sys.stderr, flush=True)
            while recorder.poll() is None and check():
                time.sleep(.5)
            raise RuntimeError('recording route disconnected')


def main(command):
    try:
        filtered(command)
    except (OSError, sp.SubprocessError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        print(f'dictate: WebRTC unavailable ({exc}); using raw capture', file=sys.stderr, flush=True)
        os.execvp(command[0], command)
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main(sys.argv[1:])
