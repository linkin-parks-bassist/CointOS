"""Linux process-tree actuator. EOF means revoke, even on controller SIGKILL.

The inherited flock keeps the next controller out until all children are reaped.
This helper reports observations only; it never chooses whether to relaunch.
"""
import ctypes
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time


def drain(group, grace):
    deadline = time.monotonic() + grace
    try:
        os.killpg(group, signal.SIGTERM)
    except ProcessLookupError:
        pass
    children = Path(f'/proc/self/task/{os.getpid()}/children')
    while True:
        try:
            if os.waitpid(-1, os.WNOHANG)[0]:
                continue
        except ChildProcessError:
            return
        if time.monotonic() >= deadline:
            # Reparented descendants include children which changed process group.
            # Unreaped children cannot have their PIDs recycled under us.
            for pid in children.read_text().split():
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
        time.sleep(.005)


def run(grace, argv):
    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0):  # PR_SET_CHILD_SUBREAPER
        raise OSError('cannot supervise descendants')
    if select.select([0], [], [], 0)[0]:
        return {'revoked': True}
    child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        fd = os.pidfd_open(child.pid)
        try:
            select.select([0, fd], [], [])
        finally:
            os.close(fd)
        # Leave the PID allocated until drain has signalled the group, even
        # when the leader exited first. Prefer an observed exit over revocation.
        status = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if status is None:
            return {'revoked': True}
        code = status.si_status if status.si_code == os.CLD_EXITED else -status.si_status
        return {'exit_code': code}
    finally:
        drain(child.pid, grace)
        child.wait()  # drain reaped it, so Popen has no outstanding child


if __name__ == '__main__':
    result = Path(sys.argv[1])
    try:
        observation = run(float(sys.argv[2]), sys.argv[3:])
    except OSError as error:
        observation = {'error': str(error)}
    temp = result.with_suffix('.tmp')
    temp.write_text(json.dumps(observation))
    temp.replace(result)
