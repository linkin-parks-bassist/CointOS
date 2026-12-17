"""Resolve one GNOME Terminal at keydown. Run with system Python for GI."""
import json
import os
import re
import secrets
import sys
import time


def foreground_tty(pid, *, server=True):
    # The MCP process may have pipes on all three standard descriptors.
    with open(f'/proc/{pid}/stat') as stat:
        fields = stat.read().rsplit(') ', 1)[1].split()
    device = int(fields[4])
    # Standalone OpenCode registers its detached server. Only its direct
    # OpenCode parent may supply the terminal, never an ancestor shell.
    if not device and server and fields[0] != 'Z':
        parent = int(fields[1])
        if (os.path.basename(os.readlink(f'/proc/{pid}/exe')) == 'opencode'
                and os.path.samefile(f'/proc/{pid}/exe', f'/proc/{parent}/exe')):
            return foreground_tty(parent, server=False)
    if not device or fields[2] != fields[5]:
        return None
    path = f'/dev/pts/{os.minor(device)}'
    if os.stat(path).st_rdev == device:
        return path


# Codex may elide the last part of the UUID in the terminal title.
THREAD = re.compile(r'\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{4,12}(?=\.\.\.|…|\b)', re.I)


def terminal_rows(rows, initial_title):
    ids = set(THREAD.findall(initial_title.lower()))
    for pid, target, external in rows:
        if not (ids and external and target.startswith('codex_')):
            yield pid, target, external
    if len(ids) != 1:
        return
    # A shared app-server PID cannot identify the focused Codex TUI.
    prefix = ids.pop()
    for entry in os.listdir('/proc'):
        if entry.isdigit():
            try:
                if os.path.basename(os.readlink(f'/proc/{entry}/exe')) == 'codex':
                    yield int(entry), f'codex:{entry}:{prefix}', True
            except OSError:
                continue


def resolve(rows, window, initial_title=None):
    # Save and restore the VTE title. Only a fresh, unpredictable marker counts.
    # Hold the initial accessible object even if another window gains focus.
    markers = {}
    handles = []
    try:
        for pid, target, external in terminal_rows(rows, initial_title or ''):
            try:
                tty = foreground_tty(pid)
                if not tty:
                    continue
                if tty not in markers:
                    marker = 'voice-' + secrets.token_hex(12)
                    fd = os.open(tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
                    os.write(fd, f'\033[22;2t\033]2;{marker}\007'.encode())
                    handles.append(fd)
                    markers[tty] = (marker, set())
                markers[tty][1].add((target, external))
            except OSError:
                continue
        deadline = time.monotonic() + .45
        while markers and time.monotonic() < deadline:
            time.sleep(.015)
            title = window.get_name() or ''
            for marker, targets in markers.values():
                if marker in title:
                    if len(targets) != 1:
                        raise ValueError('Multiple sessions share this terminal')
                    return next(iter(targets))
        raise ValueError('No bound agent in the focused terminal')
    finally:
        for fd in handles:
            try:
                os.write(fd, b'\033[23;2t')
            except OSError:
                pass
            os.close(fd)


def active_terminal():
    import gi
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
    Atspi.set_timeout(250, 500)
    desktop = Atspi.get_desktop(0)
    for index in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(index)
        try:
            if app.get_name() not in ('gnome-terminal-server', 'Terminal', 'GNOME Terminal'):
                continue
            for child in range(app.get_child_count()):
                frame = app.get_child_at_index(child)
                if frame.get_state_set().contains(Atspi.StateType.ACTIVE):
                    return frame
        except Exception:
            continue
    raise ValueError('Focus a GNOME Terminal agent first')


if __name__ == '__main__':
    try:
        window = active_terminal()
        initial_title = window.get_name()
        print(json.dumps(resolve(json.load(sys.stdin), window, initial_title)))
    except ValueError as error:
        sys.exit(str(error))
