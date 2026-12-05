"""Agent folders and deterministic, batch-rotating event projections."""
import json
import math
import os
from datetime import datetime
from pathlib import Path
import tempfile
import time
from . import storage as dbs, knowledge

DEFAULT_EVENT_CHARS = 8192
DEFAULT_CONTINUATION_SECONDS = 900

POLICY_FIELDS = {'context', 'event_history', 'instructions', 'event_delivery', 'stream_event_delivery', 'startup_knowledge', 'compaction', 'continuation_seconds', 'context_reset_threshold'}
OPTIONAL_POLICY_KEYS = ('event_history', 'event_delivery', 'stream_event_delivery', 'compaction', 'startup_knowledge', 'continuation_seconds', 'instructions', 'context_reset_threshold')


def validate_delivery_mode(value, name='delivery_mode'):
    if value not in ('inject', 'queue'):
        raise ValueError(f"invalid {name}; must be 'inject' or 'queue'")
    return value


def validate_stream_event_delivery(value):
    if not isinstance(value, dict):
        raise ValueError('stream_event_delivery must be an object')
    for stream, mode in value.items():
        if mode not in ('inject', 'queue'):
            raise ValueError(f"invalid delivery mode for stream '{stream}'; must be 'inject' or 'queue'")
    return value


def validate_compaction(value):
    if not isinstance(value, bool):
        raise ValueError('compaction must be a boolean')
    return value


def validate_continuation_seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError('continuation_seconds must be finite and nonnegative')
    return value


def validate_context_reset_threshold(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0 or value >= 1:
        raise ValueError('context_reset_threshold must be a finite number strictly between 0 and 1')
    return float(value)


def configured_personal_directory(identity):
    """Return the explicit personal folder from an identity record or definition."""
    value = identity.get('personal_directory') if isinstance(identity, dict) else None
    if value is None and isinstance(identity, dict) and isinstance(identity.get('definition'), dict):
        value = identity['definition'].get('personal_directory')
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError('personal_directory must be a nonempty path string')
    return Path(value).expanduser().resolve()


def identity_directory(root, identity):
    """Resolve the one owning folder for identity config, events and memory.

    Explicit personal_directory wins, then the parent of the retained private
    knowledge tree, then the legacy root/identities/<id> layout.
    """
    personal = configured_personal_directory(identity)
    if personal is not None:
        return personal
    private = identity.get('private_tree') if isinstance(identity, dict) else None
    if private:
        return Path(private).expanduser().resolve().parent
    ident = identity.get('id') if isinstance(identity, dict) else identity
    return Path(root).expanduser().resolve() / 'identities' / str(ident)


def identity_knowledge(root, identity):
    """Return the knowledge tree owned by the identity's personal folder."""
    if configured_personal_directory(identity) is None and isinstance(identity, dict) and identity.get('private_tree'):
        return Path(identity['private_tree']).expanduser().resolve()
    return identity_directory(root, identity) / '.knowledge'


def atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(text); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def policy(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError('event_history must be an object')
    maximum, trim = value.get('max_events'), value.get('trim_events')
    if type(maximum) is not int or type(trim) is not int or not 1 <= trim <= maximum:
        raise ValueError('event_history needs max_events >= trim_events >= 1')
    if type(value.get('max_event_chars',DEFAULT_EVENT_CHARS)) is not int or value.get('max_event_chars',DEFAULT_EVENT_CHARS)<1:
        raise ValueError('max_event_chars must be a positive integer')
    include = value.get('include', [])
    if not isinstance(include, list) or any(not isinstance(rule, dict) or not isinstance(rule.get('stream'), str)
            or not isinstance(rule.get('equals', {}), dict) for rule in include):
        raise ValueError('event_history include must be scoped stream filters')
    return value


def register(directory, definition, global_tree=None):
    directory = Path(directory)
    cleaned = {key: value for key, value in definition.items()
               if not (key in OPTIONAL_POLICY_KEYS and value is None)}
    policy(cleaned.get('event_history'))
    if 'event_delivery' in cleaned:
        validate_delivery_mode(cleaned['event_delivery'], 'event_delivery')
    if 'stream_event_delivery' in cleaned:
        validate_stream_event_delivery(cleaned['stream_event_delivery'])
    if 'compaction' in cleaned:
        validate_compaction(cleaned['compaction'])
    if 'continuation_seconds' in cleaned:
        validate_continuation_seconds(cleaned['continuation_seconds'])
    if 'context_reset_threshold' in cleaned:
        validate_context_reset_threshold(cleaned['context_reset_threshold'])
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not (directory / 'agent.json').exists():
        config = {key: value for key, value in cleaned.items() if key != 'context'}
        config['startup_knowledge'] = cleaned.get('startup_knowledge', ['where/am/i.md'])
        knowledge.bootstrap(directory, cleaned.get('context',''), global_tree)
        atomic(directory / 'agent.json', json.dumps(config, indent=2) + '\n')
    return directory


def configuration(directory, global_tree=None):
    directory = Path(directory)
    value = json.loads((directory / 'agent.json').read_text())
    for key in OPTIONAL_POLICY_KEYS:
        if value.get(key) is None:value.pop(key,None)
    policy(value.get('event_history'))
    if 'event_delivery' in value:
        validate_delivery_mode(value['event_delivery'], 'event_delivery')
    if 'stream_event_delivery' in value:
        validate_stream_event_delivery(value['stream_event_delivery'])
    if 'compaction' in value:
        validate_compaction(value['compaction'])
    if 'continuation_seconds' in value:
        validate_continuation_seconds(value['continuation_seconds'])
    if 'context_reset_threshold' in value:
        validate_context_reset_threshold(value['context_reset_threshold'])
    if 'instructions' in value:
        relative=Path(value['instructions']);legacy=(directory/relative).resolve()
        if relative.is_absolute() or not legacy.is_relative_to(directory.resolve()):
            raise ValueError('legacy startup file must stay inside the agent folder')
        archive=directory/'legacy'/relative.name
        source=legacy if legacy.exists() else archive
        # A saved archive proves the persona migration. A generic tree alone does not.
        knowledge.bootstrap(directory,source.read_text(),global_tree)
        value.pop('instructions');value['startup_knowledge']=['where/am/i.md']
        atomic(directory/'agent.json',json.dumps(value,indent=2)+'\n')
        if legacy.exists():
            archive.parent.mkdir(exist_ok=True);legacy.replace(archive)
    return value, knowledge.startup(directory,value,global_tree)



def field(value, path):
    for key in path.split('.'):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def selected(events, config):
    return [event for event in events if any(rule['stream'] == event['stream']
        and all(field(event, path) == expected for path, expected in rule.get('equals', {}).items())
        for rule in config.get('include', []))]


def window(events, config):
    policy(config)
    excess = max(0, len(events) - config['max_events'] + 1)
    start = ((excess + config['trim_events'] - 1) // config['trim_events']) * config['trim_events']
    return events[start:]


def readable_time(value):
    try:return datetime.fromtimestamp(float(value)).astimezone().isoformat(timespec='seconds')
    except (TypeError,ValueError,OverflowError,OSError):return 'unknown'


def telegram_id(source):
    """Telegram's own message id, so a brief alone is enough to react to or edit that message."""
    identifier = source.get('message_id') if isinstance(source, dict) else None
    return '' if identifier is None else ' (telegram message_id ' + str(identifier) + ')'


def brief(event, path, limit=DEFAULT_EVENT_CHARS):
    payload = event.get('payload')
    if event.get('type') == 'telegram.message' and isinstance(payload, dict) and isinstance(payload.get('message'), dict):
        message = payload['message']
        sender = message.get('from') if isinstance(message.get('from'), dict) else {}
        body = message.get('text')
        if body is None:
            body = message.get('caption')
        if body is None:
            body = '[attachment]'
        description = ('Telegram message received from ' + str(sender.get('id')) + telegram_id(message)
            + ': ' + str(body))
        replied_to = message.get('reply_to_message')
        if isinstance(replied_to, dict):
            description += ' | Reply to Telegram message' + telegram_id(replied_to)
            quote = message.get('quote')
            quoted_text = quote.get('text') if isinstance(quote, dict) else None
            replied_text = quoted_text or replied_to.get('text') or replied_to.get('caption')
            if replied_text:
                description += ': ' + str(replied_text)
    elif event.get('type') == 'telegram.message.delivered' and isinstance(payload, dict):
        receipt = payload.get('receipt') if isinstance(payload.get('receipt'), dict) else {}
        result = receipt.get('result') if isinstance(receipt.get('result'), dict) else {}
        body = payload.get('text') if isinstance(payload.get('text'), str) else str(payload.get('method', 'delivery'))
        description = ('Telegram delivery of ' + str(payload.get('method', 'message')) + telegram_id(result)
            + ': ' + str(body))
    elif isinstance(payload, dict) and isinstance(payload.get('text'), str):
        description = payload['text']
    elif isinstance(payload, dict) and payload.get('path'):
        description = str(payload['path'])
    else:
        description = dbs.canonical(payload)
    description = ' '.join(description.split())
    if len(description) > limit:
        description = description[:max(0,limit-3)] + '...' if limit>=3 else description[:limit]
    return (
        'Event ' + str(event.get('id', '')) + ' | ' + readable_time(event.get('at')) + ' | ' + str(event.get('stream', '')) + ' | '
        + str(event.get('type', '')) + ' | ' + str(event.get('publisher', '')) + '\n\n' + description + '\n\nFull event: ' + str(path)
    )


def delivery_brief(directory,event,path,limit,*,current):
    cached=directory/'context'/'event_delivery_times'/(event['id']+'.txt')
    prepared=None
    try:prepared=cached.read_text()
    except FileNotFoundError:pass
    text=brief(event,path,limit)
    if prepared is not None:return text+'\nContext prepared at: '+prepared
    if not current:return text
    prepared=readable_time(time.time())
    cached.parent.mkdir(parents=True,exist_ok=True)
    fd,temporary=tempfile.mkstemp(dir=cached.parent)
    try:
        with os.fdopen(fd,'w') as output:output.write(prepared)
        try:os.link(temporary,cached)
        except FileExistsError:prepared=cached.read_text()
        return text+'\nContext prepared at: '+prepared
    finally:os.unlink(temporary)


def packet(directory, definition, events, current, global_tree=None):
    directory = register(directory, definition, global_tree)
    config, instructions = configuration(directory, global_tree)
    continuation = validate_continuation_seconds(config.get('continuation_seconds', DEFAULT_CONTINUATION_SECONDS))
    setting = policy(config.get('event_history'))
    expected = {key: value for key, value in definition.items() if key not in POLICY_FIELDS}
    actual = {key: value for key, value in config.items() if key not in POLICY_FIELDS}
    if actual != expected:
        raise ValueError('agent execution binding changed on disk; explicitly rebind it before delivery')
    candidates = selected([event for event in events if event['seq'] <= current['seq']], setting) if setting else []
    if not any(event['id'] == current['id'] for event in candidates):
        candidates.append(current)
    candidates.sort(key=lambda event: event['seq'])
    retained = window(candidates, setting) if setting else [current]
    # The wake's current event is never dropped, including trim==max_events.
    if not retained or retained[-1]['id'] != current['id']:
        retained = [event for event in retained if event['id'] != current['id']]
        retained.append(current)
    messages = []
    for event in retained:
        path = directory / 'events' / (event['id'] + '.json')
        text = json.dumps(event, ensure_ascii=False, indent=2) + '\n'
        try:existing=path.read_text()
        except (OSError,UnicodeError):existing=None
        if existing != text:atomic(path,text)
        messages.append({'role': 'user', 'content': delivery_brief(directory,event,path,
            (setting or {}).get('max_event_chars',DEFAULT_EVENT_CHARS),current=event['id']==current['id'])})
    atomic(directory / 'context/window.json', json.dumps({'version': 1, 'policy': setting,
        'events': [event['id'] for event in retained]}, indent=2) + '\n')
    current_text = messages[-1]['content']
    payload = current.get('payload') or {}
    if (current.get('type') == 'telegram.message'
            and str(current.get('publisher', '')).startswith('source:')
            and isinstance(payload, dict) and payload.get('route') == 'bound'
            and isinstance(payload.get('message'), dict)):
        sender = payload['message'].get('from')
        if isinstance(sender, dict) and sender.get('id') is not None and not sender.get('is_bot'):
            current_text += (
                '\n\nThis is a new Telegram message from the user. Acknowledge the specific request '
                'in your own words as your first action. Call tools.cointos.send_message in Code Mode '
                'with to="user", your brief acknowledgement as text, and reply_to='
                + json.dumps(current['id']) + '. This must be your only tool call before reading '
                'the full event, looking anything up, or continuing other work. Send the '
                'acknowledgement even if you can answer the request straight away.'
            )
    context = {'version': 1, 'instructions': instructions, 'history': messages[:-1],
        'wake': '', 'preserve_native_history': False, 'continuation_seconds': continuation}
    return {'text': current_text, 'context': context}


def delivery_mode(config, stream, subscription):
    stream_map = config.get('stream_event_delivery') if isinstance(config, dict) else None
    stream_override = stream_map.get(stream['id']) if isinstance(stream_map, dict) else None
    for candidate in (
        subscription.get('delivery_mode') if isinstance(subscription, dict) else None,
        stream_override,
        stream.get('delivery_mode') if isinstance(stream, dict) else None,
        config.get('event_delivery') if isinstance(config, dict) else None,
        'inject',
    ):
        if candidate is not None:
            return validate_delivery_mode(candidate)
    return 'inject'
