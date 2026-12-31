"""Bounded teardown of an already-owned process, never a job execution budget."""
import contextlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

STOP_GRACE_SECONDS=3.0


def worker_child(command):
    # Arm parent death in a fresh interpreter, never preexec_fn in a threaded worker.
    return [sys.executable, '-I', '-S', __file__, str(os.getpid()), *command]


def alive(pid,started=None):
    try:
        parts=Path(f'/proc/{pid}/stat').read_text().split(') ',1)[1].split()
        return parts[0] not in ('Z','X') and (started is None or parts[19]==started)
    except (OSError,IndexError):return False


def stop(pid,*,process=None,group=False,grace=None):
    grace=STOP_GRACE_SECONDS if grace is None else grace
    # Keep the PID allocated while signals are in flight, even if its leader exits.
    fd=-1
    try:
        with contextlib.suppress(OSError,AttributeError):fd=os.pidfd_open(pid)
        send=os.killpg if group else os.kill
        if process is not None and not group:send=lambda _pid,sig:process.send_signal(sig)
        with contextlib.suppress(ProcessLookupError):send(pid,signal.SIGTERM)
        deadline=time.monotonic()+grace
        while (process.poll() is None if process is not None else alive(pid)) and time.monotonic()<deadline:
            time.sleep(.01)
        # A group leader can exit before its native/tool children do.
        if group or (process.poll() is None if process is not None else alive(pid)):
            with contextlib.suppress(ProcessLookupError):send(pid,signal.SIGKILL)
        if process is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):process.wait(timeout=grace)
    finally:
        if fd>=0:os.close(fd)


if __name__ == '__main__':
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0):  # PR_SET_PDEATHSIG
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    # Death before prctl would not deliver a signal.
    if os.getppid() != int(sys.argv[1]):
        sys.exit(1)
    os.execvp(sys.argv[2], sys.argv[2:])
