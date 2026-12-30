"""Descriptor-based local path authorisation for Hub attachment transfer.

The caller is the effective station binding produced by service tool dispatch,
including lineage-merged ``forbidden_roots``. The base grant is
``filesystem_roots`` when present (even if empty), otherwise the station
directory as in ``cointos_scheduler.worker.filesystem_roots``; read grants add
``read_paths`` and ``knowledge_read``, write grants add ``knowledge_write``.
Sandboxed stations are confined to their workspace.

Paths are authorised before opening and then walked with ``dir_fd`` traversal
and ``O_NOFOLLOW`` so symlink swaps cannot redirect the opened descriptor.
Destination creation is exclusive and never overwrites.
"""
import errno
import os
import stat
from collections.abc import Mapping
from urllib.parse import urlsplit

READ_FIELDS = ('read_paths', 'knowledge_read')
WRITE_FIELDS = ('knowledge_write',)
O_CLOEXEC = getattr(os, 'O_CLOEXEC', 0)
O_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | O_CLOEXEC
O_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | O_CLOEXEC | os.O_NONBLOCK
O_CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | O_CLOEXEC


def _parts(path):
    return [part for part in path.split(os.sep) if part]


def _beneath(path, root):
    return root == os.sep or path == root or path.startswith(root + os.sep)


def _resolve_list(value, label):
    if value is None:
        return []
    if not isinstance(value, (list, tuple, set, frozenset)):
        raise ValueError(f'{label} must be a list of paths')
    result = []
    for item in value:
        if not isinstance(item, (str, os.PathLike)):
            raise ValueError(f'{label} must be a list of paths')
        text = os.fspath(item)
        if not isinstance(text, str) or not text.strip() or '\x00' in text:
            raise ValueError(f'{label} must contain nonempty paths without null bytes')
        resolved = os.path.realpath(os.path.expanduser(text))
        if resolved not in result:
            result.append(resolved)
    return result


def _grants(caller, access):
    if not isinstance(caller, Mapping):
        raise ValueError('caller binding is required')
    forbidden = _resolve_list(caller.get('forbidden_roots', []), 'forbidden_roots')
    workspace = None
    sandbox = caller.get('sandbox')
    if sandbox:
        if not isinstance(sandbox, Mapping):
            raise ValueError('sandbox binding must be a mapping')
        if access == 'write' and sandbox.get('readonly_workspace'):
            raise ValueError('sandbox workspace is read-only')
        raw = sandbox.get('workspace') or caller.get('directory')
        if not isinstance(raw, str) or not raw.strip() or '\x00' in raw:
            raise ValueError('sandbox workspace is unavailable')
        workspace = os.path.realpath(os.path.expanduser(raw))
        return [workspace], forbidden, workspace
    if 'filesystem_roots' in caller:
        roots = _resolve_list(caller.get('filesystem_roots'), 'filesystem_roots')
    else:
        directory = caller.get('directory')
        if not isinstance(directory, str) or not directory.strip() or '\x00' in directory:
            raise ValueError('station directory is required')
        roots = [os.path.realpath(os.path.expanduser(directory))]
    for field in READ_FIELDS if access == 'read' else WRITE_FIELDS:
        if field in caller:
            for root in _resolve_list(caller.get(field), field):
                if root not in roots:
                    roots.append(root)
    return roots, forbidden, workspace


def _local(service):
    endpoint = service.get('config', {}).get('scheduler_url')
    if endpoint and urlsplit(endpoint).hostname not in ('127.0.0.1', 'localhost', '::1'):
        raise ValueError('A remote station path cannot be opened on the Hub controller')


def _locate(caller, path, access):
    roots, forbidden, workspace = _grants(caller, access)
    if not isinstance(path, (str, os.PathLike)):
        raise ValueError('path must be a string or path-like object')
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw.strip() or '\x00' in raw:
        raise ValueError('path must be a nonempty string without null bytes')
    expanded = os.path.expanduser(raw)
    if workspace is not None:
        if expanded == '/workspace':
            expanded = workspace
        elif expanded.startswith('/workspace/'):
            expanded = os.path.join(workspace, expanded[len('/workspace/'):])
    if not os.path.isabs(expanded):
        directory = workspace if workspace is not None else caller.get('directory')
        if not isinstance(directory, str) or not directory.strip() or '\x00' in directory:
            raise ValueError('relative path requires a station directory')
        expanded = os.path.join(os.path.realpath(os.path.expanduser(directory)), expanded)
    canonical = os.path.abspath(expanded)
    if canonical == os.sep:
        raise ValueError('path must name a file')
    label = 'source path' if access == 'read' else 'destination path'
    if any(_beneath(canonical, denied) for denied in forbidden):
        raise ValueError(f'{label} is inside a protected root')
    matches = [root for root in roots if _beneath(canonical, root)]
    if not matches:
        raise ValueError(f'{label} is outside the station {access} grants')
    return canonical, max(matches, key=len)


def _walk(base, components, create):
    base_parts = _parts(base)
    fd = os.open(os.sep, os.O_RDONLY | os.O_DIRECTORY | O_CLOEXEC)
    try:
        for index, component in enumerate(base_parts + list(components)):
            may_create = create and index >= len(base_parts)
            try:
                child = os.open(component, O_DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not may_create:
                    raise
                try:
                    os.mkdir(component, 0o777, dir_fd=fd)
                except FileExistsError:
                    pass
                try:
                    child = os.open(component, O_DIR_FLAGS, dir_fd=fd)
                except OSError as error:
                    if error.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise ValueError('path contains a symbolic link or non-directory component') from error
                    raise
            except OSError as error:
                if error.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise ValueError('path contains a symbolic link or non-directory component') from error
                raise
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_fd(canonical, root, access, flags, mode, create):
    if os.path.isdir(root):
        if canonical == root:
            if access == 'read':
                raise ValueError('source path is not a regular file')
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), canonical)
        base, relative = root, _parts(canonical[len(root):])
    elif canonical == root:
        base, relative = os.path.dirname(root) or os.sep, [os.path.basename(root)]
    else:
        raise ValueError(f'path is outside the station {access} grants')
    parent = _walk(base, relative[:-1], create)
    try:
        try:
            return os.open(relative[-1], flags, mode, dir_fd=parent)
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise ValueError('path contains a symbolic link') from error
            raise
    finally:
        os.close(parent)


def open_source(service, caller, path):
    """Return a readable binary file for an authorised regular source file."""
    _local(service)
    canonical, root = _locate(caller, path, 'read')
    fd = _open_fd(canonical, root, 'read', O_READ_FLAGS, 0, False)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('source path is not a regular file')
        return os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise


def create_destination(service, caller, path):
    """Return an exclusively created binary file for an authorised destination."""
    _local(service)
    canonical, root = _locate(caller, path, 'write')
    fd = _open_fd(canonical, root, 'write', O_CREATE_FLAGS, 0o600, True)
    try:
        return os.fdopen(fd, 'wb')
    except BaseException:
        os.close(fd)
        raise
