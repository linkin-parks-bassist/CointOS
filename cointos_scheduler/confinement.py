"""Inherited Linux Landlock boundary and bubblewrap forbidden-root mask."""
import ctypes
import json
import os
from pathlib import Path
import platform
import shutil
import sys

ACCESS_EXECUTE = 1 << 0
ACCESS_WRITE_FILE = 1 << 1
ACCESS_READ_FILE = 1 << 2
ACCESS_READ_DIR = 1 << 3
ACCESS_TRUNCATE = 1 << 14

WRITE_DIR_RIGHTS = ACCESS_WRITE_FILE | sum(1 << bit for bit in range(4, 15))
WRITE_FILE_RIGHTS = ACCESS_WRITE_FILE | ACCESS_TRUNCATE
READ_DIR_RIGHTS = ACCESS_READ_FILE | ACCESS_READ_DIR


class _Ruleset(ctypes.Structure):
    _fields_ = [('handled_access_fs', ctypes.c_uint64)]


class _Beneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [('allowed_access', ctypes.c_uint64), ('parent_fd', ctypes.c_int32)]


def _mask_targets(forbidden):
    """Resolve aliases without opening protected directory contents."""
    if not forbidden:
        return []
    if not isinstance(forbidden, (list, tuple, set, frozenset)):
        raise ValueError('forbidden paths must be a collection')
    paths = []
    for item in forbidden:
        if not isinstance(item, (str, os.PathLike)):
            raise ValueError('forbidden path must be a path')
        text = os.fspath(item)
        if not isinstance(text, str) or not text.strip() or '\x00' in text:
            raise ValueError('forbidden path must be nonempty without null bytes')
        path = Path(text).expanduser().resolve()
        if path.exists() and not path.is_dir():
            raise ValueError('forbidden root must be a directory')
        # A missing root must stay denied if it is later created.
        paths.append(path)
    minimal = []
    for path in sorted(set(paths), key=lambda p: len(p.parts)):
        if not any(path.is_relative_to(parent) for parent in minimal):
            minimal.append(path)
    return [str(path) for path in minimal]


def bwrap_command(forbidden, command, cwd=None):
    """Wrap command in a bubblewrap mount/user/PID namespace masking forbidden directories."""
    targets = _mask_targets(forbidden)
    if not targets:
        return list(command)
    bwrap = shutil.which('bwrap')
    if not bwrap:
        raise RuntimeError('bubblewrap (bwrap) is required to mask forbidden roots')
    args = [
        bwrap,
        '--die-with-parent',
        '--unshare-user',
        '--unshare-pid',
        '--cap-drop', 'ALL',
        '--dev-bind', '/', '/',
        '--proc', '/proc',
    ]
    for path in targets:
        args.extend(['--perms', '000', '--tmpfs', path, '--remount-ro', path])
    if cwd is not None:
        args.extend(['--chdir', str(cwd)])
    args.extend(['--', *command])
    return args


def restrict(paths, reads=None):
    if platform.machine() not in ('x86_64', 'aarch64'):
        raise RuntimeError('project write boundary needs supported Landlock syscall numbers')
    libc = ctypes.CDLL(None, use_errno=True)

    def checked(number, *args):
        result = libc.syscall(number, *args)
        if result < 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        return result

    if checked(444, None, 0, 1) < 3:
        raise RuntimeError('project write boundary requires Landlock ABI 3 or newer')
    handled = WRITE_DIR_RIGHTS | (READ_DIR_RIGHTS if reads is not None else 0)
    rules = _Ruleset(handled)
    fd = checked(444, ctypes.byref(rules), ctypes.sizeof(rules), 0)
    try:
        for name in paths:
            path = Path(name).expanduser().resolve(strict=True)
            parent = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rights = WRITE_DIR_RIGHTS if path.is_dir() else WRITE_FILE_RIGHTS
                rule = _Beneath(rights, parent)
                checked(445, fd, 1, ctypes.byref(rule), 0)
            finally:
                os.close(parent)
        if reads is not None:
            for category, rights in (('trees', READ_DIR_RIGHTS), ('files', ACCESS_READ_FILE), ('directories', ACCESS_READ_DIR)):
                for name in reads.get(category, []):
                    path = Path(name).expanduser().resolve(strict=True)
                    parent = os.open(path, os.O_PATH | os.O_CLOEXEC)
                    try:
                        rule = _Beneath(rights if path.is_dir() else ACCESS_READ_FILE, parent)
                        checked(445, fd, 1, ctypes.byref(rule), 0)
                    finally:
                        os.close(parent)
        if libc.prctl(38, 1, 0, 0, 0):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        checked(446, fd, 0)
    finally:
        os.close(fd)


if __name__ == '__main__':
    restrict(json.loads(sys.argv[1]), json.loads(os.environ.pop('COINTOS_SCHEDULER_READ_PATHS', 'null')))
    os.execvpe(sys.argv[2], sys.argv[2:], os.environ)
