"""Supervise a standalone Halogen inference container, independently of agent policy."""
import argparse
import json
from pathlib import Path
import signal
import subprocess
import threading
import time
import urllib.request


def state(name):
    result=subprocess.run(['podman','inspect',name],capture_output=True,text=True)
    return json.loads(result.stdout)[0] if result.returncode==0 else None


def ensure(config):
    current=state(config['container'])
    if current and current['State']['Running']:return
    if current:subprocess.run(['podman','rm',config['container']],check=True,stdout=subprocess.DEVNULL)
    root=Path(config['state']).expanduser();root.mkdir(parents=True,exist_ok=True,mode=0o700)
    original=subprocess.check_output(['podman','run','--rm','--entrypoint','cat',config['image'],'/halogen/tools/serve_api.py'],text=True)
    hook='    app.state.raw_tokens = raw_tokens\n'
    if original.count(hook)!=1:raise RuntimeError('inference frontend lacks the native-control extension point')
    frontend=root/'serve_api.py';frontend.write_text(original.replace(hook,hook+'    from control import install\n    install(app, tok, engine)\n'))
    command=['podman','run','-d','--name',config['container'],'--device','/dev/kfd','--device','/dev/dri',
        '--group-add','keep-groups','--ipc=host','--ulimit','memlock=-1:-1',
        '-p',f"127.0.0.1:{config.get('port',8731)}:8731",
        '-v',str(Path(config['weights']).expanduser())+':/models:ro',
        '-v',str(frontend)+':/halogen/tools/serve_api.py:ro',
        '-v',str(Path(__file__).with_name('halogen_control.py'))+':/halogen/tools/control.py:ro']
    context=config.get('context',131072)
    environment={'HALOGEN_CTX':context,'HALOGEN_KV_POOL_POSITIONS':2*context,'HALOGEN_KV_SLOTS':1,
        'HALOGEN_MAX_TOK':8192,'HALOGEN_PROMPT_CACHE':2,'HALOGEN_ENABLE_THINKING':0,'HF_HUB_OFFLINE':1,
        **config.get('environment',{})}
    for key,value in environment.items():command+=['-e',f'{key}={value}']
    subprocess.run([*command,config['image']],check=True,stdout=subprocess.DEVNULL)


def info(config):
    request=urllib.request.Request(f"http://127.0.0.1:{config.get('port',8731)}/control",json.dumps({'op':'info'}).encode(),{'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=3) as response:return json.load(response)['result']


def control_health(config):
    """Probe the same serialized gate as inference, without changing model state."""
    request=urllib.request.Request(f"http://127.0.0.1:{config.get('port',8731)}/control",
        b'{"op":"health"}',{'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=config.get('control_health_timeout',120)) as response:
        if json.load(response).get('result',{}).get('ok') is not True:
            raise RuntimeError('native control health probe failed')


def retry_delay(config,failures,running):
    """Seconds before the next attempt. A running container is still loading or
    being probed, so poll quickly; an exited one failed to start (a deterministic
    pin refusal, for example), so back off exponentially instead of recreating it
    in a hot loop."""
    if running:return config.get('poll_seconds',3)
    return min(config.get('retry_max_seconds',60),config.get('retry_seconds',3)*2**max(0,failures-1))


def supervise(config, stop):
    ensure(config)
    status=info(config)  # Readiness may take several probes while model weights load.
    try:
        control_health(config)
    except Exception as error:
        if not stop.is_set():
            # A responsive info endpoint cannot establish that native work runs.
            # Only the inference container is replaced; agent sessions stay local.
            subprocess.run(['podman','stop','--time','5',config['container']],
                           check=True,stdout=subprocess.DEVNULL,timeout=15)
        operation=status.get('control_operation')
        raise RuntimeError(f'native control probe failed; active operation: {operation}') from error


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True)
    args=parser.parse_args();config=json.loads(args.config.expanduser().read_text());stop=threading.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.set())
    try:
        failures=0
        while not stop.is_set():
            try:
                supervise(config,stop)
                failures=0;delay=config.get('poll_seconds',3)
            except Exception as error:
                print(f'Inference service retrying: {type(error).__name__}: {error}',flush=True)
                try:running=bool((state(config['container']) or {}).get('State',{}).get('Running'))
                except Exception:running=False
                failures=0 if running else failures+1
                delay=retry_delay(config,failures,running)
            stop.wait(delay)
    finally:
        subprocess.run(['podman','stop','--time','60',config['container']],stdout=subprocess.DEVNULL)


if __name__=='__main__':main()
