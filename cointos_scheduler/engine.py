"""Supervise a standalone Halogen inference container, independently of agent policy."""
import argparse
import json
import os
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


def compact_stalls():
    """Read the host compaction counter; missing evidence must not defer recovery."""
    try:
        for line in Path('/proc/vmstat').read_text().splitlines():
            key,value=line.split()
            if key=='compact_stall':return int(value)
    except (OSError,ValueError):
        pass
    return None


def control_health(config):
    """Probe the same serialized gate as inference, without changing model state."""
    request=urllib.request.Request(f"http://127.0.0.1:{config.get('port',8731)}/control",
        b'{"op":"health"}',{'Content-Type':'application/json'})
    timeout=config.get('control_health_timeout',120)
    started=time.monotonic();before=compact_stalls()
    try:
        response=urllib.request.urlopen(request,timeout=timeout)
    except TimeoutError:
        after=compact_stalls()
        # Halogen's native watchdog already tolerates host compaction for 900s.
        # Preserve that bounded grace only with evidence of compaction during
        # this probe; an ordinary wedged gate still uses the short timeout.
        grace=float(config.get('compaction_health_timeout',
            config.get('environment',{}).get('HALOGEN_ENGINE_WATCHDOG_DEFER_S',900)))
        remaining=grace-(time.monotonic()-started)
        if before is None or after is None or after<=before or remaining<=0:raise
        print(f'Native health probe timed out during host compaction; retrying within {grace:g}s total budget',flush=True)
        response=urllib.request.urlopen(request,timeout=remaining)
    with response:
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


def begin_warmup_window(config):
    """Open a bounded inference window while a cold model pins and loads.

    A Halogen start needs about a minute to listen while the scheduler's
    retryable inference.error loop reaches its 5-attempt cap in about 8 s.
    The sidecar already treats that retryable failure as expected collateral
    of a maintenance window targeting inference, so the supervisor declares
    one for its own warm-up.  An existing operator or restart window is
    reused untouched and is never closed here.  Returns the opened profile,
    or None when no window was opened by this process.
    """
    profile=config.get('maintenance_profile')
    if not isinstance(profile,str) or not profile:return None
    try:seconds=int(config.get('warmup_window_seconds',120))
    except (TypeError,ValueError):seconds=120
    from cointos.health_guardian import GUARDIAN_UNIT,maintenance,read_window
    try:
        if read_window(os.getuid(),profile,GUARDIAN_UNIT.exists()):return None
        maintenance('begin',profile,['inference'],seconds,'inference engine warm-up')
    except Exception as error:
        print(f'Inference warm-up window unavailable: {type(error).__name__}: {error}',flush=True)
        return None
    return profile


def end_warmup_window(profile):
    """Close only a window this supervisor opened after verified readiness."""
    from cointos.health_guardian import maintenance
    try:
        maintenance('end',profile,None,None,None)
    except Exception as error:
        print(f'Inference warm-up window end failed: {type(error).__name__}: {error}',flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True)
    args=parser.parse_args();config=json.loads(args.config.expanduser().read_text());stop=threading.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.set())
    warmup=None
    try:
        failures=0
        warmup=begin_warmup_window(config)
        while not stop.is_set():
            try:
                supervise(config,stop)
                failures=0;delay=config.get('poll_seconds',3)
                if warmup:
                    end_warmup_window(warmup);warmup=None
            except Exception as error:
                print(f'Inference service retrying: {type(error).__name__}: {error}',flush=True)
                try:running=bool((state(config['container']) or {}).get('State',{}).get('Running'))
                except Exception:running=False
                # Loading is not recovery: retain failed-start history until
                # the serialized health probe actually succeeds.
                if not running:failures+=1
                delay=retry_delay(config,failures,running)
            stop.wait(delay)
    finally:
        # A clean stop closes its own warm-up window; an unexpected process
        # death leaves it to expire so a fast restart reuses the same bounded
        # window instead of extending suppression.
        if warmup and stop.is_set():end_warmup_window(warmup)
        subprocess.run(['podman','stop','--time','60',config['container']],stdout=subprocess.DEVNULL)


if __name__=='__main__':main()
