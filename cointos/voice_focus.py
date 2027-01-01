"""Resolve one GNOME Terminal at keydown. Run with system Python for GI."""
import hashlib
import json
import os
import re
import secrets
import subprocess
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
THREAD = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}(?:-[0-9a-f]{4}){0,2}(?:-[0-9a-f]{1,12})?(?:\.\.\.|…)?', re.I)


def thread_prefix(title):
    # Older running TUIs have "activity name | project" without thread-id.
    # Keep the window title out of argv and diagnostics.
    # Codex changes activity decorations while awaiting an answer or approval.
    title = re.sub(r'^(?:[\u2800-\u28ff]|[^\w\s]+)\s+', '', title.strip())
    title = re.sub(r'^(?:Working|Waiting for (?:input|approval|response)|Needs input|'
                   r'Awaiting (?:input|approval)|Question)\s*(?:[|:·—-]\s*)', '', title, flags=re.I)
    first, sep, _ = title.partition(' | ')
    field = first.strip()
    if THREAD.fullmatch(field):
        return field.lower().rstrip('.…')
    if field and sep and not field.endswith(('...', '…')):
        return 'name-' + hashlib.sha256(field.encode()).hexdigest()
    return ''


def terminal_rows(rows, initial_title):
    prefix = thread_prefix(initial_title)
    for pid, target, external in rows:
        if not (external and target.startswith('codex_')):
            yield pid, target, external
    # Verify the foreground TUI even if its title hasn't populated yet.
    for entry in os.listdir('/proc'):
        if entry.isdigit():
            try:
                if os.path.basename(os.readlink(f'/proc/{entry}/exe')).removesuffix(' (deleted)') == 'codex':
                    yield int(entry), f'codex:{entry}:{prefix}', True
            except OSError:
                continue


def display_rows(rows):
    """Probe the outer terminal for a Gofer pane displayed by a tmux client."""
    clients = None
    for pid, target, external in rows:
        if external and target.startswith('cointos-harness_'):
            try:
                tty = foreground_tty(pid)
                if not tty:
                    continue
                if clients is None:
                    clients = {}
                    result = subprocess.run(
                        ['tmux', 'list-clients', '-F', '#{pane_tty} #{client_pid}'],
                        capture_output=True, text=True, timeout=.25)
                    for line in result.stdout.splitlines():
                        fields = line.split()
                        if len(fields) == 2 and fields[1].isdigit():
                            clients.setdefault(fields[0], []).append(int(fields[1]))
                if tty in clients:
                    for client in clients[tty]:
                        yield client, target, external
                    continue
            except (OSError, subprocess.TimeoutExpired):
                pass
        yield pid, target, external


def frame_title(window):
    # AT-SPI can cache the pre-marker name throughout the synchronous probe.
    window.clear_cache()
    return window.get_name() or ''


def resolve(rows, window, initial_title=None, *, switching=False):
    # Save and restore the VTE title. Only a fresh, unpredictable marker counts.
    # Hold the initial accessible object even if another window gains focus.
    markers = {}
    handles = []
    try:
        candidates = rows if switching else terminal_rows(rows, initial_title or '')
        for pid, target, external in display_rows(candidates):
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
        deadline = time.monotonic() + .65
        retry = time.monotonic() + .15
        while markers and time.monotonic() < deadline:
            time.sleep(.015)
            title = frame_title(window)
            for marker, targets in markers.values():
                if marker in title:
                    if len(targets) != 1:
                        raise ValueError('Multiple sessions share this terminal')
                    target, external = next(iter(targets))
                    if external and target.startswith('codex:') and target.endswith(':'):
                        raise ValueError('Focused Codex terminal has no readable thread ID or full name')
                    return target, external
            if time.monotonic() >= retry:
                # A TUI spinner can overwrite the probe before GNOME sees it.
                for fd, (marker, _) in zip(handles, markers.values()):
                    try:
                        os.write(fd, f'\033]2;{marker}\007'.encode())
                    except OSError:
                        pass
                retry = time.monotonic() + .15
        raise ValueError('No bound agent in the focused terminal' +
                         (' (title probe missed)' if markers else ' (no foreground binding)'))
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
        # An already-running recorder can still invoke the previous flag.
        switching = '--switching' in sys.argv or '--opencode' in sys.argv
        initial_title = None if switching else frame_title(window)
        result = resolve(json.load(sys.stdin), window, initial_title, switching=switching)
        if switching:
            from gi.repository import Atspi
            window.clear_cache()
            if not window.get_state_set().contains(Atspi.StateType.ACTIVE):
                raise ValueError('Focus changed during click')
        print(json.dumps(result))
    except ValueError as error:
        sys.exit(str(error))
