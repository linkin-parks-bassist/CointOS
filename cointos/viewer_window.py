"""One desktop viewer per caller-selected identity or job; no agent execution state."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import time


@contextmanager
def _lock(path):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def _read(path):
    try:return json.loads(path.read_text())
    except (OSError,ValueError):return {}


def _start(pid):
    try:
        fields=Path(f'/proc/{pid}/stat').read_text().split(') ',1)[1].split()
        return fields[19] if fields[0] not in ('Z','X') else None
    except (OSError,IndexError):return None


def _live(record):return bool(record.get('start')) and _start(record.get('pid'))==record['start']


def _write(path,record):
    path.write_text(json.dumps(record)+'\n');path.chmod(0o600)


def _focus(title):
    command=shutil.which('wmctrl')
    return bool(command) and subprocess.run([command,'-F','-a',title],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0


def popup(path,title,command,kind='tui',if_closed=False):
    from cointos_scheduler.viewer import desktop_environment
    path=Path(path)
    with _lock(path):
        old=_read(path)
        if _live(old):
            if if_closed:return False
            if old.get('kind')==kind and _focus(old.get('title',title)):return False
        if not old.get('pid') and old.get('created',0)>time.time()-10:return False
        ticket=secrets.token_urlsafe(16)
        _write(path,{'ticket':ticket,'created':time.time(),'title':title,'kind':kind})
    try:
        if _live(old):
            os.kill(old['pid'],signal.SIGTERM)
            for _ in range(60):
                if not _live(old):break
                time.sleep(.05)
            else:raise RuntimeError('existing viewer did not close; no additional window opened')
        terminal=shutil.which('gnome-terminal')
        if not terminal:raise ValueError('gnome-terminal is unavailable')
        # Open a dedicated viewer window without reusing old terminal tabs.
        arguments=[terminal,'--window','--hide-menubar','--',*command,'--viewer-registry',str(path),'--viewer-ticket',ticket]
        subprocess.run(arguments,env=desktop_environment(os.environ),
                       stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
                       start_new_session=True,check=True,timeout=10)
        return True
    except BaseException:
        with _lock(path):
            if _read(path).get('ticket')==ticket:_write(path,old)
        raise


@contextmanager
def claim(path,ticket,title,kind):
    path=Path(path)
    with _lock(path):
        record=_read(path)
        allowed=record.get('ticket')==ticket if ticket else not _live(record)
        if allowed:
            ticket=ticket or secrets.token_urlsafe(16)
            _write(path,{'ticket':ticket,'pid':os.getpid(),'start':_start(os.getpid()),'title':title,'kind':kind})
    try:yield allowed
    finally:
        if allowed:
            with _lock(path):
                if _read(path).get('ticket')==ticket:path.unlink(missing_ok=True)
