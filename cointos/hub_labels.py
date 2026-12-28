"""Public display metadata. Never derive descriptions from private instructions."""
import json
import re
from pathlib import Path

from . import cron


def labels(root, group):
    try:
        data = json.loads((Path(root) / 'hub-labels.json').read_text())
        section = data.get(group) if isinstance(data, dict) else None
    except (OSError, ValueError):
        return {}
    if not isinstance(section, dict):
        return {}
    return {key: text.strip() for key, text in section.items() if public_line(text)}


def public_line(value):
    if not (isinstance(value, str) and value.isprintable() and value.strip()
            and len(value) <= 160 and not value.lstrip().startswith(('{', '['))):
        return False
    if re.search(r'\b(?:event_|evt_|ses_)[A-Za-z0-9_-]{8,}|\bschedule\.[\w.-]+', value):
        return False
    # Even public captions must not repeat the timer expression.
    fields = value.split()
    for i in range(len(fields) - 4):
        try:
            cron.parse(' '.join(fields[i:i+5]))
        except ValueError:
            continue
        return False
    return True


def human_name(value):
    words = re.sub(r'[-_.]+', ' ', value).strip()
    words = re.sub(r'\b(?:[0-9]{1,4}(?:am|pm)|am|mid|pm\d+|[0-9]{8})\b', '', words)
    words = ' '.join(words.split())
    return words[:1].upper() + words[1:]


def schedule_info(source, overrides):
    ident = source['id']
    namespace, _, name = ident.removeprefix('schedule.').partition('.')
    owner = source.get('owner')
    if not owner and ident.startswith('schedule.') and name and namespace != 'ephemeral':
        owner = namespace
    purpose = overrides.get(ident) or source.get('public_purpose')
    if not public_line(purpose):
        label = name if ident.startswith('schedule.') and name else ident
        label = re.sub(r'([_.-]|^)[a-f0-9]{8,}$', '', label)
        purpose = human_name(label) or 'Scheduled reminder'
    owner = owner if public_line(owner) else None
    return {'purpose': purpose, 'owner': human_name(owner) if owner else None, 'owner_id': owner}


def clock(hour, minute):
    return f"{hour % 12 or 12}:{minute:02d}{'am' if hour < 12 else 'pm'}"


def joined(items):
    items = list(items)
    return ' and '.join((', '.join(items[:-1]), items[-1])) if len(items) > 1 else items[0]


def recurrence(expression):
    """Describe the scheduler's actual five-field semantics, including day OR."""
    try:
        minutes, hours, dates, months, weekdays = cron.parse(expression)
    except ValueError:
        return 'Schedule needs correction'
    days = {d % 7 for d in weekdays}
    names = 'Sunday Monday Tuesday Wednesday Thursday Friday Saturday'.split()
    date = '' if len(dates) == 31 else 'On day ' + joined(map(str, sorted(dates))) + ' of the month'
    if dates == set(range(1, 32, 2)):
        date = 'On odd dates'
    week = ''
    if days == {1, 2, 3, 4, 5}:
        week = 'Weekdays'
    elif days == {0, 6}:
        week = 'Weekends'
    elif len(days) < 7:
        week = joined(names[i] + 's' for i in sorted(days))
    fields = expression.split()
    either = all(not fields[i].startswith('*') for i in (2, 4))
    if either and (not date or not week):
        when = 'Daily'
    else:
        when = (' or ' if either else ' and ').join(x for x in (date, week) if x) or 'Daily'
    if len(months) < 12:
        when += ' in ' + joined(name.title() for name, m in cron.MONTHS.items() if m in months)
    if len(minutes) * len(hours) <= 12:
        return when + ' at ' + joined(clock(h, m) for h in sorted(hours) for m in sorted(minutes))
    step = sorted(minutes)[1] if len(minutes) > 1 else 60
    if len(minutes) == 60:
        cadence = 'every minute'
    elif minutes == set(range(0, 60, step)) and 60 % step == 0:
        cadence = 'every hour' if step == 60 else f'every {step} minutes'
    else:
        cadence = 'at ' + joined(map(str, sorted(minutes))) + ' minutes past each hour'
    if len(hours) != 24:
        cadence += ' during the hours starting at ' + joined(clock(h, 0) for h in sorted(hours))
    return when + ', ' + cadence
