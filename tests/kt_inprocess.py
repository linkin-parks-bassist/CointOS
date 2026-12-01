"""Run small Python CLI scripts in-process for quick tests.

Some tests point COINTOS_KT at their own fake kt script. Spawning an interpreter
for each call costs tens of milliseconds, so quick tests execute the script with
`runpy` under the same argv, cwd, environment and stdin, capturing its output
and exit code as `subprocess.run` would. A lock serialises the process-wide
state this swaps.
"""
import contextlib
import io
import os
import runpy
import subprocess
import sys
import threading
import traceback

_LOCK = threading.RLock()


def python_script(path):
    try:
        with open(path, 'rb') as stream:
            first = stream.readline(200)
    except OSError:
        return False
    return first.startswith(b'#!') and b'python' in first


def _execute(path):
    try:
        runpy.run_path(path, run_name='__main__')
    except SystemExit as error:
        code = error.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr)
        return 1
    except Exception:
        traceback.print_exc()
        return 1
    return 0


def run(argv, cwd=None, env=None, input=None):
    stdout, stderr = io.StringIO(), io.StringIO()
    with _LOCK:
        saved_env, saved_cwd, saved_argv, saved_stdin = dict(os.environ), os.getcwd(), sys.argv, sys.stdin
        try:
            if env is not None:
                os.environ.clear()
                os.environ.update(env)
            if cwd is not None:
                os.chdir(cwd)
            sys.argv = [str(item) for item in argv]
            sys.stdin = io.StringIO(input or '')
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = _execute(str(argv[0]))
        finally:
            sys.argv, sys.stdin = saved_argv, saved_stdin
            os.chdir(saved_cwd)
            os.environ.clear()
            os.environ.update(saved_env)
    return subprocess.CompletedProcess(list(argv), code, stdout.getvalue(), stderr.getvalue())
