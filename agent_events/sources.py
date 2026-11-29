"""Replaceable source polling functions over explicit durable cursors."""
import fnmatch
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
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
        return [observation('timer.due', {'scheduled_at': at, 'observed_at': now,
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
    output = []
    while due <= now:
        output.append(observation('timer.due', {'scheduled_at': due, 'observed_at': now,
            **({'instruction': config['message']} if config.get('message') else {})}, due))
        next_due = following(due)
        if next_due is None:
            return output, {**state, 'next': due, 'finished': True}
        if next_due <= due:
            raise ValueError('schedule interval cannot advance this timestamp')
        due = next_due
        if missed == 'latest' and due <= now:
            output.clear()
    return output, {**state, 'next': due}


def startup(config, cursor, now):
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    if cursor and cursor.get('boot') == boot:
        return [], cursor
    return [observation('machine.started', {'boot_id': boot, 'observed_at': now}, boot)], {'boot': boot}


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
    for item in result['result']:
        kind = next((key for key in item if key != 'update_id'), None)
        value = item.get(kind) or {}
        actor = (value.get('from') or value.get('user') or {}).get('id') if isinstance(value, dict) else None
        if actor in config['allowed_users']:
            message = value if kind in ('message', 'edited_message', 'business_message', 'edited_business_message') else value.get('message', {})
            message = message if isinstance(message, dict) else {}
            chat = message.get('chat', {}).get('id')
            bound = not config.get('allowed_chats') or chat in config['allowed_chats']
            output.append(observation(('telegram.message' if kind == 'message' else 'telegram.' + str(kind)) if bound else 'telegram.unbound_chat',
                {'bot': config['bot'], 'update_id': item['update_id'], 'kind': kind, 'message': message,
                 'route': 'bound' if bound else 'unbound', 'event': value}, item['update_id']))
        offset = item['update_id'] + 1
    return output, {'offset': offset}


POLL = {'filesystem': files, 'timer': timer, 'startup': startup, 'telegram': telegram}


def poll(config, cursor, now):
    if config['kind'] == 'plugin':
        return importlib.import_module(config['module']).poll(config, cursor, now)
    return POLL[config['kind']](config, cursor, now)
