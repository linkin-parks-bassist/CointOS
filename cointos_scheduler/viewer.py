"""Follow an owned native session; the terminal client never owns agent execution."""
import json
import os
from pathlib import Path
import signal
import subprocess
import time
from . import client, worker


def desktop_environment(env):
    """Restore GUI/clipboard variables only for the user's unsandboxed viewer."""
    env=dict(env)
    try:
        output=subprocess.check_output(['systemctl','--user','show-environment'],text=True,timeout=3)
        for line in output.splitlines():
            key,sep,value=line.partition('=')
            if sep and key in ('DISPLAY','WAYLAND_DISPLAY','XAUTHORITY','XDG_SESSION_TYPE',
                               'DBUS_SESSION_BUS_ADDRESS','XDG_RUNTIME_DIR'):
                env[key]=value
    except (OSError,subprocess.SubprocessError):
        pass
    env['PATH']=str(Path.home()/'.local/bin')+os.pathsep+env.get('PATH',os.defpath)
    return env


def _close(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:process.wait(timeout=3)
        except subprocess.TimeoutExpired:process.kill();process.wait()


def _exit_viewer(_signal, _frame):
    raise SystemExit(0)


def attach(root, ident, resolve=None, revision=None):
    root=Path(root).expanduser().resolve(strict=True)
    controller=json.loads((root/'controller.json').read_text())
    token=(root/'token').read_text().strip()
    executable=worker.binary(controller['config'])
    process,current=None,None
    previous = None
    previous_handler=signal.signal(signal.SIGTERM,_exit_viewer)
    try:
        while True:
            if process is not None and process.poll() in (0,130):return
            if process is not None and process.poll() is not None:
                process,current=None,None
            try:
                stamp = revision() if revision else None
                if stamp is not None and previous == stamp and process is not None:
                    time.sleep(2)
                    continue
                selected=resolve() if resolve else ident
                instance=client.call(controller['url'],token,'instances/'+selected,timeout=3)
                if instance['state'] in ('deleted','complete'):return
                binding=(selected,instance.get('server_url'),instance.get('server_pid'),instance['session'])
                ready=instance['state'] not in ('stopped','failed') and bool(binding[1])
                if process is not None and (binding!=current or not ready):
                    _close(process);process,current=None,None
                if ready and binding!=current:
                    controller=json.loads((root/'controller.json').read_text())
                    directory=root/'instances'/selected
                    worker.native(instance['server_url'],(directory/'password').read_text(),'session/'+instance['session'])
                    env=desktop_environment({**os.environ,'OPENCODE_PASSWORD':(directory/'password').read_text()})
                    for kind in ('state','data','cache'):
                        home = directory / f'viewer-{kind}'
                        home.mkdir(exist_ok=True, mode=0o700)
                        env[f'XDG_{kind.upper()}_HOME'] = str(home)
                    preferences=json.loads(env.get('OPENCODE_CLI_CONFIG_CONTENT') or '{}')
                    # Native exploration groups can hide thoughts even when thinking is shown.
                    preferences['session']={**preferences.get('session',{}),
                                            'thinking':'show','grouping':'none','verbosity':'high'}
                    preferences['tabs']={'mode':'off'}
                    env['OPENCODE_CLI_CONFIG_CONTENT']=json.dumps(preferences)
                    process=subprocess.Popen([executable,'--server',instance['server_url'],'--session',instance['session']],
                                             cwd=instance['station']['directory'],env=env)
                    current=binding
                previous = stamp
            except (OSError,ValueError):
                # Keep the terminal while its controller/server is being replaced.
                pass
            time.sleep(2.0 if process is not None and current is not None else 0.5)
    finally:
        _close(process)
        signal.signal(signal.SIGTERM,previous_handler)
