"""Replaceable source polling functions over explicit durable cursors."""
import contextlib
import ctypes
import fnmatch
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import subprocess
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta
from . import cron


def observation(kind, payload, key):
    return {'type': kind, 'payload': payload, 'key': str(key)}


def _granted_file(path, roots, forbidden=None):
    """Open a resolved target beneath a granted root without following changed links."""
    resolved=path.resolve(strict=True)
    if forbidden and any(resolved.is_relative_to(Path(item)) for item in forbidden):
        raise PermissionError('file is inside protected root')
    if roots is not None:
        root=next((Path(item) for item in roots if resolved.is_relative_to(Path(item))),None)
        if root is None:raise PermissionError('file is outside source read grants')
    # Walk from / so an ancestor changed into a symlink cannot redirect reads.
    directory=os.open('/',os.O_PATH|os.O_DIRECTORY)
    try:
        for part in resolved.parts[1:-1]:
            following=os.open(part,os.O_PATH|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=directory)
            os.close(directory);directory=following
        return os.fdopen(os.open(resolved.name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=directory),'rb')
    finally:os.close(directory)


def _glob_pruned(base, parts, denied_paths, seen):
    if not parts:
        if base not in seen:
            seen.add(base)
            yield base
        return
    try:
        resolved_base = base.resolve()
    except OSError:
        return
    if any(resolved_base.is_relative_to(denied) for denied in denied_paths):
        return
    head, *tail = parts
    if head == '**':
        yield from _glob_pruned(base, tail, denied_paths, seen)
        try:
            entries = list(os.scandir(base))
        except OSError:
            return
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                yield from _glob_pruned(base / entry.name, parts, denied_paths, seen)
        return
    try:
        entries = list(os.scandir(base))
    except OSError:
        return
    for entry in entries:
        if not fnmatch.fnmatchcase(entry.name, head):
            continue
        child = base / entry.name
        if not tail:
            if child not in seen:
                seen.add(child)
                yield child
        elif entry.is_dir(follow_symlinks=True):
            yield from _glob_pruned(child, tail, denied_paths, seen)


def files(config, cursor, now):
    root = Path(config['path']).expanduser().resolve()
    roots=config.get('read_roots')
    forbidden=[str(Path(item).expanduser().resolve()) for item in config.get('forbidden_roots',[])]
    if roots is not None and not any(root.is_relative_to(Path(item)) for item in roots):
        raise PermissionError('source path is outside granted read roots')
    if forbidden and any(root.is_relative_to(Path(item)) for item in forbidden):
        raise PermissionError('source path overlaps protected root')
    pattern=config.get('glob','*')
    if Path(pattern).is_absolute() or '..' in Path(pattern).parts:
        raise ValueError('filesystem glob must stay beneath its source path')
    previous = (cursor or {}).get('files', {})
    single = root.is_file() if root.exists() else (
        config.get('file', False) or (cursor or {}).get('file', False) or str(root) in previous
    )
    if not single and not root.is_dir():
        raise FileNotFoundError('source directory unavailable')
    denied_paths = [Path(item) for item in forbidden]
    if single:
        candidates = [root]
    elif denied_paths and any(denied.is_relative_to(root) for denied in denied_paths):
        candidates = list(_glob_pruned(root, Path(pattern).parts, denied_paths, set()))
    else:
        candidates = list(root.glob(pattern))
    snapshot = {}
    for path in candidates:
        if path.is_file():
            try:
                with (_granted_file(path,roots,forbidden) if (roots is not None or forbidden) else path.open('rb')) as stream:
                    checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
                    stat = os.fstat(stream.fileno())
            except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
                continue
            except (OSError, RuntimeError):
                # A temporarily unreadable candidate is not a deletion.
                if str(path) in previous:snapshot[str(path)]=previous[str(path)]
                continue
            snapshot[str(path)] = {'sha256': checksum, 'mtime_ns': stat.st_mtime_ns, 'size': stat.st_size}
    if cursor is None and config.get('initial', 'baseline') == 'baseline':
        return [], {'files': snapshot, 'revision': 0, **({'file': True} if single else {})}
    previous = (cursor or {}).get('files', {})
    revision = (cursor or {}).get('revision', 0) + 1
    output = []
    for path, metadata in sorted(snapshot.items()):
        kind = 'file.created' if path not in previous else 'file.modified' if metadata != previous[path] else None
        if kind:
            output.append(observation(kind, {'path': path, **metadata}, f'{revision}:{path}'))
    for path in sorted(previous.keys() - snapshot.keys()):
        output.append(observation('file.deleted', {'path': path, 'previous': previous[path]}, f'{revision}:{path}'))
    return output, {'files': snapshot, 'revision': revision, **({'file': True} if single else {})}


_IN_MODIFY = 0x00000002
_IN_ATTRIB = 0x00000004
_IN_CLOSE_WRITE = 0x00000008
_IN_MOVED_FROM = 0x00000040
_IN_MOVED_TO = 0x00000080
_IN_CREATE = 0x00000100
_IN_DELETE = 0x00000200
_IN_DELETE_SELF = 0x00000400
_IN_MOVE_SELF = 0x00000800
_FILE_WATCH_MASK = (
    _IN_MODIFY | _IN_ATTRIB | _IN_CLOSE_WRITE | _IN_MOVED_FROM | _IN_MOVED_TO
    | _IN_CREATE | _IN_DELETE | _IN_DELETE_SELF | _IN_MOVE_SELF
)
_INOTIFY_LIBC = None


def _inotify_libc():
    global _INOTIFY_LIBC
    if _INOTIFY_LIBC is None:
        libc = ctypes.CDLL('libc.so.6', use_errno=True)
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_init1.restype = ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        libc.inotify_rm_watch.restype = ctypes.c_int
        _INOTIFY_LIBC = libc
    return _INOTIFY_LIBC


class FileWatcher:
    """Linux inotify watcher for filesystem sources so idle watches never poll."""

    def __init__(self, config, max_watches=256):
        self.config = config
        self.max_watches = max_watches
        self.fd = -1
        self._watched = {}
        self.complete = False

    def _watch_dirs(self):
        root = Path(self.config['path']).expanduser().resolve()
        roots = self.config.get('read_roots')
        forbidden = [Path(item).expanduser().resolve() for item in self.config.get('forbidden_roots', [])]
        if roots is not None and not any(root.is_relative_to(Path(item)) for item in roots):
            return [], False
        if forbidden and any(root.is_relative_to(item) for item in forbidden):
            return [], False
        pattern = self.config.get('glob', '*')
        if Path(pattern).is_absolute() or '..' in Path(pattern).parts:
            return [], False
        if self.config.get('file', False) or root.is_file() or not root.exists():
            parent = root.parent
            if parent.is_dir():
                return [parent], True
            return [], False
        if not root.is_dir():
            return [], False
        dirs = [root]
        recursive = '**' in Path(pattern).parts or len(Path(pattern).parts) > 1
        if not recursive:
            return dirs, True
        queue = [root]
        while queue:
            current = queue.pop(0)
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                child = Path(entry.path)
                try:
                    resolved = child.resolve()
                except OSError:
                    continue
                if forbidden and any(resolved.is_relative_to(item) for item in forbidden):
                    continue
                if len(dirs) >= self.max_watches:
                    return dirs, False
                dirs.append(child)
                queue.append(child)
        return dirs, True

    def refresh(self):
        try:
            libc = _inotify_libc()
            if self.fd < 0:
                fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
                if fd < 0:
                    return False
                self.fd = fd
            dirs, complete = self._watch_dirs()
            if not dirs:
                self.complete = False
                return False
            wanted = {str(d) for d in dirs}
            for old_path in list(self._watched):
                if old_path not in wanted:
                    wd = self._watched.pop(old_path)
                    libc.inotify_rm_watch(self.fd, wd)
            for path in wanted:
                if path not in self._watched:
                    wd = libc.inotify_add_watch(self.fd, os.fsencode(path), _FILE_WATCH_MASK)
                    if wd < 0:
                        complete = False
                    else:
                        self._watched[path] = wd
            self.complete = complete and bool(self._watched)
            return bool(self._watched)
        except OSError:
            self.complete = False
            return False

    def drain(self):
        if self.fd < 0:
            return False
        got = False
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                break
            except OSError:
                break
            if not data:
                break
            got = True
        return got

    def close(self):
        if self.fd >= 0:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = -1
        self._watched.clear()
        self.complete = False


def parse_at(value, zone=None):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise ValueError('schedule timestamp must be finite')
        return float(value)
    if not isinstance(value,str) or not value.strip():raise ValueError('schedule timestamp must be ISO-8601 or numeric')
    value=value.strip()
    result = datetime.fromisoformat(value[:-1]+'+00:00' if value.endswith(('Z','z')) else value)
    if result.tzinfo is None:
        if not zone:
            raise ValueError('schedule needs an offset or explicit timezone')
        try:result = result.replace(tzinfo=ZoneInfo(zone))
        except (KeyError,ValueError) as error:raise ValueError('unsupported timezone') from error
    return result.timestamp()


def daily_at(config, instant, days=0):
    zone = ZoneInfo(config.get('timezone') or 'UTC')
    day = datetime.fromtimestamp(instant, zone).date() + timedelta(days=days)
    hour, minute = map(int, config['daily'].split(':'))
    return datetime.combine(day, datetime.min.time(), tzinfo=zone).replace(hour=hour, minute=minute).timestamp()


from . import system_metrics


def validate_when(when, *, read_roots=None, forbidden_roots=None):
    """Validate a single or composable declarative condition (`metric`, `path`, `all`/`any`/`not`)."""
    return system_metrics.validate_when(when, read_roots=read_roots, forbidden_roots=forbidden_roots)


def evaluate_when(when, *, read_roots=None, forbidden_roots=None, service=None, now=None, overrides=None):
    """Evaluate a condition tree and return ``(matched, observed_dict)``."""
    return system_metrics.evaluate_when(
        when, read_roots=read_roots, forbidden_roots=forbidden_roots,
        service=service, now=now, overrides=overrides,
    )


def metric(config, cursor, now):
    """Edge-triggered watch over named system metrics and/or file predicates."""
    when = config.get('when')
    if when is None:
        raise ValueError('metric source requires a when condition')
    validate_when(when, read_roots=config.get('read_roots'), forbidden_roots=config.get('forbidden_roots'))
    trigger = config.get('trigger', 'enter')
    if trigger not in ('enter', 'exit', 'change', 'while'):
        raise ValueError('metric trigger must be enter, exit, change or while')
    for_seconds = config.get('for_seconds', 0.0)
    if isinstance(for_seconds, bool) or not isinstance(for_seconds, (int, float)) or not math.isfinite(for_seconds) or for_seconds < 0:
        raise ValueError('for_seconds must be a finite non-negative number')
    cooldown = config.get('cooldown_seconds', 0.0)
    if isinstance(cooldown, bool) or not isinstance(cooldown, (int, float)) or not math.isfinite(cooldown) or cooldown < 0:
        raise ValueError('cooldown_seconds must be a finite non-negative number')

    if config.get('_validate_only'):
        return [], dict(cursor or {})

    matched, observed = evaluate_when(
        when, read_roots=config.get('read_roots'), forbidden_roots=config.get('forbidden_roots'),
        service=config.get('_service'), now=now, overrides=config.get('_metric_overrides'),
    )
    prev = dict(cursor or {})
    was_active = bool(prev.get('active', False))
    true_since = prev.get('true_since')
    last_fired = prev.get('last_fired_at')
    fire_count = int(prev.get('fire_count', 0))

    if matched:
        if true_since is None:
            true_since = now
        sustained = (now - float(true_since)) >= float(for_seconds)
    else:
        true_since = None
        sustained = False

    cooldown_ok = last_fired is None or (now - float(last_fired)) >= float(cooldown)
    output = []
    next_active = was_active

    if sustained and not was_active:
        next_active = True
        if trigger in ('enter', 'change') and cooldown_ok:
            fire_count += 1
            last_fired = now
            output.append(observation('metric.entered', {
                'observed': observed, 'observed_at': now, 'trigger': trigger,
                **({'instruction': config['message']} if config.get('message') else {}),
            }, f'enter:{fire_count}'))
        elif trigger == 'while' and cooldown_ok:
            fire_count += 1
            last_fired = now
            output.append(observation('metric.matched', {
                'observed': observed, 'observed_at': now, 'trigger': trigger,
                **({'instruction': config['message']} if config.get('message') else {}),
            }, f'while:{fire_count}'))
    elif not matched and was_active:
        next_active = False
        if trigger in ('exit', 'change') and cooldown_ok:
            fire_count += 1
            last_fired = now
            output.append(observation('metric.exited', {
                'observed': observed, 'observed_at': now, 'trigger': trigger,
                **({'instruction': config['message']} if config.get('message') else {}),
            }, f'exit:{fire_count}'))
    elif sustained and was_active and trigger == 'while' and cooldown_ok:
        fire_count += 1
        last_fired = now
        output.append(observation('metric.matched', {
            'observed': observed, 'observed_at': now, 'trigger': trigger,
            **({'instruction': config['message']} if config.get('message') else {}),
        }, f'while:{fire_count}'))

    next_state = {
        'active': next_active,
        'true_since': true_since,
        'last_fired_at': last_fired,
        'fire_count': fire_count,
    }
    return output, next_state


def timer(config, cursor, now):
    if sum(key in config for key in ('at', 'cron', 'daily', 'every_seconds')) > 1:
        raise ValueError('select exactly one timer schedule')
    state = dict(cursor or {})
    interval = config.get('every_seconds')
    if interval is not None and (isinstance(interval, bool) or not isinstance(interval, (int, float))
                                 or not math.isfinite(interval) or interval <= 0):
        raise ValueError('every_seconds must be finite and positive')
    missed = config.get('missed', 'catch_up')
    if missed not in ('catch_up', 'latest'):
        raise ValueError('missed must be catch_up or latest')
    when = config.get('when')
    if when is not None:
        validate_when(when, read_roots=config.get('read_roots'), forbidden_roots=config.get('forbidden_roots'))
    recurring = any(key in config for key in ('cron', 'daily', 'every_seconds'))
    deadline = parse_at(config['at'], config.get('timezone')) if 'at' in config else None
    if state.get('finished') and (recurring or state.get('next') != deadline):
        state.pop('finished'); state.pop('next', None)

    def following(instant):
        if interval is not None:
            return instant + interval
        if 'cron' in config:
            return cron.after(config['cron'], config.get('timezone') or 'UTC', instant)
        if 'daily' in config:
            today = daily_at(config, instant)
            return today if today > instant else daily_at(config, instant, 1)
        return None

    if config.get('legacy_event') is not None and not state.get('legacy_event_consumed'):
        pending = config['legacy_event']
        at = parse_at(pending.get('at', pending.get('due_at', now)), config.get('timezone'))
        state['legacy_event_consumed'] = True
        due = following(now) if recurring else deadline
        state['next']=due if due is not None else at
        state.pop('finished',None)
        if not recurring and (due is None or due<=now):state['finished']=True
        key = 'legacy:' + str(pending.get('id', at))
        return [observation('timer.due', {'scheduled_at': at,
            'legacy_event': pending, 'instruction': config.get('message', '')}, key)], state

    due = state.get('next')
    if deadline is not None and due != deadline:
        due = deadline
    if due is None:
        due = deadline if deadline is not None else following(now)
    if due is None:
        raise ValueError('timer requires at, cron, daily or every_seconds')
    if state.get('finished') or due > now:
        return [], {**state, 'next': due}
    if missed == 'latest':
        if interval is not None:
            due += math.floor((now - due) / interval) * interval
        elif 'daily' in config:
            latest = daily_at(config, now)
            if latest > now:
                latest = daily_at(config, now, -1)
            due = max(due, latest)
    when_matched = True
    observed_map = None
    observed_value = None
    if when is not None:
        when_matched, observed_map = evaluate_when(
            when, read_roots=config.get('read_roots'), forbidden_roots=config.get('forbidden_roots'),
            service=config.get('_service'), now=now, overrides=config.get('_metric_overrides'))
        if len(observed_map) == 1:
            observed_value = next(iter(observed_map.values()))
    output = []
    skipped = 0
    while due <= now:
        if when_matched:
            payload = {'scheduled_at': due, **({'instruction': config['message']} if config.get('message') else {})}
            if when is not None:
                payload['observed'] = observed_map
                if observed_value is not None:
                    payload['observed_value'] = observed_value
                if isinstance(when, dict) and 'path' in when:
                    payload['condition_path'] = when['path']
            output.append(observation('timer.due', payload, due))
        else:
            skipped += 1
        next_due = following(due)
        if next_due is None:
            next_state = {**state, 'next': due, 'finished': True}
            if skipped:
                next_state.update(skipped=int(state.get('skipped', 0)) + skipped,
                                  last_skipped_at=now,
                                  last_observed=observed_value if (isinstance(observed_map, dict) and len(observed_map) == 1) else observed_map)
            return output, next_state
        if next_due <= due:
            raise ValueError('schedule interval cannot advance this timestamp')
        due = next_due
        if missed == 'latest' and due <= now:
            output.clear()
    next_state = {**state, 'next': due}
    if skipped:
        next_state.update(skipped=int(state.get('skipped', 0)) + skipped,
                          last_skipped_at=now,
                          last_observed=observed_value if (isinstance(observed_map, dict) and len(observed_map) == 1) else observed_map)
    return output, next_state


def startup(config, cursor, now):
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    if cursor and cursor.get('boot') == boot:
        return [], cursor
    return [observation('machine.started', {'boot_id': boot}, boot)], {'boot': boot}


def telegram(config, cursor, now):
    from .telegram import credentials
    token = credentials(config)
    if not token:
        raise ValueError('Telegram credential environment variable unavailable')
    body = {'offset': (cursor or {}).get('offset'), 'timeout': 0, 'allowed_updates': config.get('updates', ['message'])}
    request = urllib.request.Request('https://api.telegram.org/bot' + token + '/getUpdates',
        json.dumps(body).encode(), {'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=config.get('timeout', 30)) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError('Telegram polling failed (HTTP ' + str(error.code) + '); cursor retained') from None
    except Exception:
        raise RuntimeError('Telegram polling failed; cursor retained') from None
    if not isinstance(result, dict) or not result.get('ok'):
        raise RuntimeError('Telegram polling refused; cursor retained')
    output = []
    offset = (cursor or {}).get('offset')
    allowed_users = config.get('allowed_users')
    if allowed_users is None and config.get('user_id') is not None:
        allowed_users = [config['user_id']]
    allowed_chats = config.get('allowed_chats')
    if allowed_chats is None and config.get('chat_id') is not None:
        allowed_chats = [config['chat_id']]
    for item in result['result']:
        kind = next((key for key in item if key != 'update_id'), None)
        value = item.get(kind) or {}
        actor = (value.get('from') or value.get('user') or {}).get('id') if isinstance(value, dict) else None
        if allowed_users is None or actor in allowed_users:
            message = value if kind in ('message', 'edited_message', 'business_message', 'edited_business_message') else value.get('message', {})
            message = message if isinstance(message, dict) else {}
            chat = message.get('chat', {}).get('id')
            bound = not allowed_chats or chat in allowed_chats
            payload = {
                'bot': config['bot'], 'update_id': item['update_id'], 'kind': kind, 'message': message,
                'route': 'bound' if bound else 'unbound', 'event': value,
            }
            if bound and config.get('stage_attachments') and config.get('staging_root'):
                from . import telegram_attachments
                staged = telegram_attachments.stage_message_attachments(message, token, config['staging_root'])
                if staged['staged']:
                    payload['staged_attachments'] = staged['staged']
                if staged['errors']:
                    payload['attachment_errors'] = staged['errors']
            if bound and config.get('transcribe_voice', True):
                from . import telegram_voice
                if telegram_voice.has_voice_or_audio(message):
                    vt = telegram_voice.transcribe_message_audio(
                        message,
                        token,
                        staged_attachments=payload.get('staged_attachments'),
                        staging_root=config.get('staging_root'),
                        timeout=float(config.get('transcribe_timeout', telegram_voice.DEFAULT_TIMEOUT)),
                    )
                    if vt is not None:
                        staged_item = vt.pop('_staged_item', None)
                        if staged_item is not None:
                            payload.setdefault('staged_attachments', []).append(staged_item)
                        payload['voice_transcription'] = vt
            output.append(observation(('telegram.message' if kind == 'message' else 'telegram.' + str(kind)) if bound else 'telegram.unbound_chat',
                payload, item['update_id']))
        offset = item['update_id'] + 1
    return output, {'offset': offset}


def _read_unit_state(unit, scope='user'):
    cmd = ['systemctl'] + (['--user'] if scope == 'user' else []) + ['show', unit, '--property=ActiveState,SubState,MainPID']
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or 'systemctl show failed').strip())
    info = {}
    for line in result.stdout.splitlines():
        if '=' in line:
            k, v = line.split('=', 1)
            info[k.strip()] = v.strip()
    return {
        'active_state': info.get('ActiveState', 'unknown'),
        'sub_state': info.get('SubState', 'unknown'),
        'main_pid': int(info['MainPID']) if info.get('MainPID', '').isdigit() else 0,
    }


def unit_state(config, cursor, now):
    unit = config.get('unit')
    if not isinstance(unit, str) or not unit.strip():
        raise ValueError('unit_state source requires unit name')
    scope = config.get('scope', 'user')
    current = _read_unit_state(unit.strip(), scope=scope)
    state = dict(cursor or {})
    prev = state.get('last')
    target_states = config.get('states')
    if prev is None and config.get('initial', 'baseline') == 'baseline':
        if target_states and current['active_state'] in target_states:
            obs = [observation('systemd.unit.state', {'unit': unit, 'scope': scope, **current, 'observed_at': now}, f"init:{current['active_state']}:{now}")]
            return obs, {'last': current, 'revision': 1}
        return [], {'last': current, 'revision': 0}
    if prev != current:
        rev = state.get('revision', 0) + 1
        if not target_states or current['active_state'] in target_states:
            return [observation('systemd.unit.changed', {
                'unit': unit, 'scope': scope, 'previous': prev, **current, 'observed_at': now,
            }, f"{rev}:{current['active_state']}:{current['sub_state']}")], {'last': current, 'revision': rev}
        return [], {'last': current, 'revision': rev}
    return [], state


def _proc_start_ticks(pid):
    try:
        raw = Path(f'/proc/{int(pid)}/stat').read_text()
    except OSError:
        return None
    rparen = raw.rfind(')')
    if rparen < 0:
        return None
    fields = raw[rparen + 2:].split()
    # field 22 in /proc/pid/stat is starttime (index 19 after comm/state)
    return int(fields[19]) if len(fields) > 19 and fields[19].isdigit() else None


def process_exit(config, cursor, now):
    pid = config.get('pid')
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError('process_exit source requires positive integer pid')
    state = dict(cursor or {})
    if state.get('finished'):
        return [], state
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    expected_boot = config.get('boot_id') or state.get('boot_id') or boot_id
    expected_ticks = config.get('start_ticks') if config.get('start_ticks') is not None else state.get('start_ticks')
    actual_ticks = _proc_start_ticks(pid) if boot_id == expected_boot else None
    if expected_ticks is None:
        if actual_ticks is None:
            return [observation('process.exited', {
                'pid': pid, 'boot_id': boot_id, 'reason': 'not_found', 'observed_at': now,
            }, f'{pid}:{boot_id}:missing')], {'boot_id': expected_boot, 'finished': True}
        return [], {'boot_id': expected_boot, 'start_ticks': actual_ticks, 'finished': False}
    if boot_id != expected_boot or actual_ticks is None or actual_ticks != expected_ticks:
        reason = 'rebooted' if boot_id != expected_boot else ('pid_reused' if actual_ticks is not None else 'exited')
        return [observation('process.exited', {
            'pid': pid, 'boot_id': expected_boot, 'start_ticks': expected_ticks, 'reason': reason, 'observed_at': now,
        }, f'{pid}:{expected_boot}:{expected_ticks}')], {'boot_id': expected_boot, 'start_ticks': expected_ticks, 'finished': True}
    return [], {'boot_id': expected_boot, 'start_ticks': expected_ticks, 'finished': False}


POLL = {
    'filesystem': files,
    'timer': timer,
    'metric': metric,
    'startup': startup,
    'telegram': telegram,
    'unit_state': unit_state,
    'unit_change': unit_state,
    'process_exit': process_exit,
}


def poll(config, cursor, now):
    if config['kind'] == 'plugin':
        return importlib.import_module(config['module']).poll(config, cursor, now)
    return POLL[config['kind']](config, cursor, now)
