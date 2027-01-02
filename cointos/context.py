"""Agent folders and deterministic, batch-rotating event projections."""
from datetime import datetime
import json
from contextlib import closing
import math
import os
from pathlib import Path
import tempfile
from . import storage as dbs, knowledge, event_display

DEFAULT_EVENT_CHARS = 8192
DEFAULT_CONTINUATION_SECONDS = 900

EXECUTION_BINDING_FIELDS = ('id', 'station', 'backend')
POLICY_FIELDS = {'context', 'event_history', 'instructions', 'event_delivery', 'stream_event_delivery', 'startup_knowledge', 'compaction', 'continuation_seconds', 'context_reset_threshold', 'child_instructions', 'release_orientation_to_children', 'priority', 'local_agent_exempt', 'spawn_stations'}
# Grant copies are owned by backend_access and discarded from definitions at storage
# ingress; a stale copy in agent.json never affects execution, so it cannot gate delivery.
NON_DURABLE_FIELDS = {'allowed_providers', 'local_only', 'disclosure_local_only'}
OPTIONAL_POLICY_KEYS = ('event_history', 'event_delivery', 'stream_event_delivery', 'compaction', 'startup_knowledge', 'continuation_seconds', 'instructions', 'context_reset_threshold', 'local_agent_exempt')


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


def _validate_filter_rules(rules, name):
    if not isinstance(rules, list):
        raise ValueError(f'event_history {name} must be scoped stream filters')
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError(f'event_history {name} must be scoped stream filters')
        stream = rule.get('stream')
        prefix = rule.get('stream_prefix')
        if stream is not None and not isinstance(stream, str):
            raise ValueError(f'event_history {name} must be scoped stream filters')
        if prefix is not None and (not isinstance(prefix, str) or not prefix):
            raise ValueError(f'event_history {name} must be scoped stream filters')
        if (stream is None) == (prefix is None):
            raise ValueError(f'event_history {name} must be scoped stream filters')
        if not isinstance(rule.get('equals', {}), dict):
            raise ValueError(f'event_history {name} must be scoped stream filters')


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
    if 'include' in value and value['include'] is not None:
        _validate_filter_rules(value['include'], 'include')
    if 'exclude' in value and value['exclude'] is not None:
        _validate_filter_rules(value['exclude'], 'exclude')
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
    if 'local_agent_exempt' in cleaned and type(cleaned['local_agent_exempt']) is not bool:
        raise ValueError('local_agent_exempt must be boolean')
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
    if 'local_agent_exempt' in value and type(value['local_agent_exempt']) is not bool:
        raise ValueError('local_agent_exempt must be boolean')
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


def _matches_rule(event, rule):
    if 'stream' in rule and rule['stream'] != event.get('stream'):
        return False
    if 'stream_prefix' in rule and not str(event.get('stream', '')).startswith(rule['stream_prefix']):
        return False
    return all(field(event, path) == expected for path, expected in rule.get('equals', {}).items())


def delivered_event_ids(db, target, *, execution=None, origin=None):
    """Return event IDs delivered to a recipient's model-facing subscriptions."""
    subscriptions = {row['id']: json.loads(row['body']) for row in db.execute(
        "SELECT id,body FROM objects WHERE kind='subscriptions' AND id IN "
        "(SELECT subscription FROM deliveries WHERE target=? AND status='accepted')", (target,))}
    lineage = None
    if execution is not None:
        lineage = {execution}
        if origin:
            lineage.update(row[0] for row in db.execute(
                "SELECT id FROM objects WHERE kind='ephemera' AND "
                "COALESCE(json_extract(body,'$.origin'),id)=?", (origin,)))
    delivered = set()
    rows = db.execute(
        "SELECT DISTINCT event, subscription FROM deliveries WHERE target=? AND status='accepted'",
        (target,),
    ).fetchall()
    for row in rows:
        sub = subscriptions.get(row['subscription'])
        if sub is not None:
            if sub.get('sink') or sub.get('condition') or sub.get('action') in ('spawn', 'respawn', 'emit'):
                continue
            sub_exec = sub.get('execution')
            if execution is None:
                if sub_exec:
                    continue
            elif sub_exec not in lineage:
                continue
        elif execution is not None:
            continue
        delivered.add(row['event'])
    if execution is None:
        # Include the persistent identity's own outbound user/mailbox messages so
        # rebuilt history after a context refresh always shows delivery receipts.
        for row in db.execute(
            "SELECT id FROM events WHERE (stream LIKE 'mailbox.%' OR stream='user.messages') "
            "AND publisher=? AND type='message.sent'",
            (target,),
        ):
            delivered.add(row['id'])
    return delivered


def conversation_reply_flags(db, identity_id, events):
    """Derive handled=true flags for inbound peer agent messages answered via explicit causation.

    User-chat messages (mailbox:*) and system unhandled-message escalations are owned
    exclusively by reply_tracking and never receive causation-derived flags here.
    """
    from . import reply_tracking
    if not identity_id or not events:
        return {}
    inbound = [
        e for e in events
        if e.get('stream') == 'agent.messages'
        and e.get('type') == 'message.sent'
        and e.get('publisher') != identity_id
        and e.get('id')
        and reply_tracking.mailbox_channel(e) is None
        and not reply_tracking.is_escalation_event(e)
    ]
    if not inbound:
        return {}
    replied_ids = set()
    ids = [e['id'] for e in inbound]
    for offset in range(0, len(ids), 400):
        batch = ids[offset:offset + 400]
        marks = ','.join('?' for _ in batch)
        for row in db.execute(
            f"SELECT DISTINCT causation FROM events WHERE publisher=? AND type='message.sent' AND causation IN ({marks})",
            (identity_id, *batch),
        ):
            if row[0]:
                replied_ids.add(row[0])
    return {eid: {'handled': True} for eid in ids if eid in replied_ids}


def history_events(db, setting, delivered_ids, through, location, provider):
    """Decode only recipient deliveries and explicitly included streams."""
    from . import disclosure
    found = {}
    query = "SELECT events.* FROM events "
    permitted = None
    if location != 'local':
        query = ("SELECT events.*, labels.body AS label_body FROM events "
                 "LEFT JOIN objects AS labels ON labels.kind='event_labels' AND labels.id=events.id ")
        permitted = disclosure.history_filter(db, location, provider)

    def collect(predicate, args):
        for row in db.execute(query + "WHERE seq<=? AND " + predicate, (through, *args)):
            if row['id'] not in found and (permitted is None or permitted(row)):
                found[row['id']] = dbs.event(row)

    ids = list(delivered_ids)
    for offset in range(0, len(ids), 400):
        batch = ids[offset:offset + 400]
        collect("events.id IN (" + ",".join("?" for _ in batch) + ")", batch)
    for rule in setting.get('include') or ():
        if rule.get('stream') is not None:
            collect("stream=?", (rule['stream'],))
        else:
            prefix = rule['stream_prefix']
            # Escape glob metacharacters so prefix matching stays literal.
            pattern = ''.join('[' + c + ']' if c in '*?[' else c for c in prefix)
            collect("stream GLOB ?", (pattern + '*',))
    return sorted(found.values(), key=lambda item: item['seq'])


def selected(events, config, *, delivered_ids=None):
    exclude = config.get('exclude') or []
    include = config.get('include')
    if delivered_ids is not None:
        extra = include or []
        return [
            event for event in events
            if (event['id'] in delivered_ids or any(_matches_rule(event, rule) for rule in extra))
            and not any(_matches_rule(event, rule) for rule in exclude)
        ]
    if include is None:
        return [event for event in events if not any(_matches_rule(event, rule) for rule in exclude)]
    return [
        event for event in events
        if any(_matches_rule(event, rule) for rule in include)
        and not any(_matches_rule(event, rule) for rule in exclude)
    ]


def window(events, config):
    policy(config)
    excess = max(0, len(events) - config['max_events'] + 1)
    start = ((excess + config['trim_events'] - 1) // config['trim_events']) * config['trim_events']
    return events[start:]


def occurrence_time(event):
    """Render the original event clock, including the offset in effect then."""
    try:
        return datetime.fromtimestamp(float(event.get('at'))).astimezone().isoformat(timespec='seconds')
    except (TypeError, ValueError, OverflowError, OSError):
        return 'time-unknown'


def telegram_id(source):
    """Telegram's own message id, so a brief alone is enough to react to or edit that message."""
    identifier = source.get('message_id') if isinstance(source, dict) else None
    return '' if identifier is None else ' (telegram message_id ' + str(identifier) + ')'


def validate_burst_seconds(value):
    if type(value) not in (float, int) or value < 0 or not math.isfinite(value):
        raise ValueError('burst_seconds must be a finite nonnegative number')
    return value


def validate_preempt(value):
    if type(value) is not bool:
        raise ValueError('preempt must be a boolean')
    return value


def validate_truncate(value):
    if type(value) is not bool:
        raise ValueError('truncate must be a boolean')
    return value


def _by_ids(db, kind, ids):
    result = {}
    keys = list(ids)
    for start in range(0, len(keys), 400):
        batch = keys[start:start + 400]
        marks = ','.join('?' for _ in batch)
        for key, body in db.execute(f'SELECT id,body FROM objects WHERE kind=? AND id IN ({marks})', (kind, *batch)):
            result[key] = json.loads(body)
    return result


def display_settings(db, events, *, interactive=False):
    fields = ('burst_seconds', 'truncate', 'preempt') if interactive else ('burst_seconds', 'truncate')
    streams = {ev['stream'] for ev in events if ev.get('stream')}
    records = _by_ids(db, 'streams', streams)
    return {stream: {k: record[k] for k in fields if k in record}
            for stream, record in records.items()}


def dictated_message(event):
    payload = event.get('payload')
    return (event.get('stream') == 'agent.messages' and event.get('type') == 'message.sent'
            and event.get('publisher') == 'mailbox:dashboard-chat' and isinstance(payload, dict)
            and payload.get('reply_via') == event['publisher'] and payload.get('dictated') is True)


class Burst:
    """One renderer per recipient projection or live inbox connection."""
    def __init__(self):
        self.previous = None

    def continues(self, event, seconds, flags):
        stream = event.get('stream', '')
        publisher = event.get('publisher')
        kind = event.get('type')
        payload = event.get('payload')
        recording = payload.get('recording') if isinstance(payload, dict) else None
        dictated = dictated_message(event)
        if seconds is None and ((dictated and recording) or (
                publisher == 'system' and kind == 'words' and stream.startswith('voice.'))):
            seconds = 10
        at = event.get('at')
        previous = self.previous
        self.previous = None
        # Unanswered fragments share a header but each needs its own reply ID.
        if dictated and flags == {'handled': False}:
            flags = None
        if not seconds or flags or not isinstance(at, (float, int)):
            return False
        key = (stream, kind, publisher, recording, payload.get('to') if dictated else None)
        self.previous = (key, at)
        return previous is not None and previous[0] == key and 0 <= at - previous[1] < seconds


def _telegram_photo_marker(payload, message, event):
    """Describe an attached Telegram photo with its local staged path or retrieval steps."""
    photos = message.get('photo')
    candidates = [p for p in photos if isinstance(p, dict) and p.get('file_id')] if isinstance(photos, list) else []
    staged_path = None
    staged = payload.get('staged_attachments')
    if isinstance(staged, list):
        for item in staged:
            if isinstance(item, dict) and item.get('kind') == 'photo':
                raw_path = item.get('path')
                if isinstance(raw_path, str) and raw_path.strip():
                    staged_path = raw_path.strip()
                    break
    if not candidates and staged_path is None:
        return None
    if staged_path is not None:
        return f'[photo attached: {staged_path}]'
    largest = max(
        candidates,
        key=lambda p: (
            p.get('file_size') or 0,
            (p.get('width') or 0) * (p.get('height') or 0),
        ),
    )
    width, height = largest.get('width'), largest.get('height')
    dims = f'{width}x{height}, ' if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0 else ''
    ref = event.get('seq') or event.get('id')
    read_hint = f'read_event(id={ref})' if isinstance(ref, int) else (f'read_event(id="{ref}")' if ref else 'read_event')
    return f'[photo attached ({dims}not downloaded): call {read_hint} for largest photo file_id, then telegram_download_file]'


def _telegram_voice_marker(payload, message, event):
    """Describe an attached Telegram voice/audio clip with local transcription underneath."""
    vt = payload.get('voice_transcription') if isinstance(payload.get('voice_transcription'), dict) else None
    kind = None
    media = None
    for candidate in ('voice', 'audio'):
        m = message.get(candidate)
        if isinstance(m, dict) and m.get('file_id'):
            kind = candidate
            media = m
            break
    if kind is None and vt is None:
        return None
    kind = kind or (vt.get('kind') if isinstance(vt, dict) else 'voice') or 'voice'
    label = 'voice clip' if kind == 'voice' else 'audio clip'
    duration = (media or {}).get('duration')
    if not isinstance(duration, (int, float)) and isinstance(vt, dict):
        duration = vt.get('duration')
    dur_str = f'{int(round(duration))}s' if isinstance(duration, (int, float)) and duration > 0 else ''

    staged_path = None
    if isinstance(vt, dict) and isinstance(vt.get('path'), str) and vt['path'].strip():
        staged_path = vt['path'].strip()
    if staged_path is None:
        staged = payload.get('staged_attachments')
        if isinstance(staged, list):
            for item in staged:
                if isinstance(item, dict) and item.get('kind') == kind:
                    raw_path = item.get('path')
                    if isinstance(raw_path, str) and raw_path.strip():
                        staged_path = raw_path.strip()
                        break

    if staged_path is not None:
        meta = f' ({dur_str})' if dur_str else ''
        header = f'[{label} attached{meta}: {staged_path}]'
    else:
        meta = f'{dur_str}, ' if dur_str else ''
        ref = event.get('seq') or event.get('id')
        read_hint = f'read_event(id={ref})' if isinstance(ref, int) else (f'read_event(id="{ref}")' if ref else 'read_event')
        header = f'[{label} attached ({meta}not downloaded): call {read_hint} for {kind} file_id, then telegram_download_file]'

    if not isinstance(vt, dict):
        return header
    status = vt.get('status')
    if status == 'ok':
        text = str(vt.get('text') or '').strip()
        return header + '\nTranscription: ' + (text if text else '(no speech detected)')
    if status == 'skipped':
        return header + '\nTranscription skipped (opt-out)'
    if status == 'failed':
        err = str(vt.get('error') or 'local ASR error').strip()
        return header + f'\nTranscription unavailable ({err})'
    return header


def _fmt_bytes(n):
    if not isinstance(n, (int, float)) or n <= 0:
        return ''
    if n >= 1024 * 1024:
        return f'{n / (1024 * 1024):.1f} MiB'
    if n >= 1024:
        return f'{n / 1024:.1f} KiB'
    return f'{int(n)} B'


def _telegram_read_hint(event):
    ref = event.get('seq') or event.get('id')
    return f'read_event(id={ref})' if isinstance(ref, int) else (f'read_event(id="{ref}")' if ref else 'read_event')


def _telegram_staged_path(payload, kind):
    staged = payload.get('staged_attachments')
    if isinstance(staged, list):
        for item in staged:
            if isinstance(item, dict) and item.get('kind') == kind:
                raw_path = item.get('path')
                if isinstance(raw_path, str) and raw_path.strip():
                    return raw_path.strip()
    return None


def _telegram_attachment_markers(payload, message, event):
    """Describe every non-voice Telegram media attachment (photo, document, video, animation, video_note, sticker)."""
    markers = []
    read_hint = _telegram_read_hint(event)
    seen_unique = set()

    # 1. Photo array
    photo_marker = _telegram_photo_marker(payload, message, event)
    if photo_marker is not None:
        markers.append(photo_marker)

    # 2. Single-object media types (check animation before document to skip Telegram's GIF duplicate)
    for kind in ('animation', 'document', 'video', 'video_note', 'sticker'):
        media = message.get(kind)
        if not isinstance(media, dict) or not media.get('file_id'):
            continue
        unique = str(media.get('file_unique_id') or '')
        if unique and unique in seen_unique:
            continue
        if unique:
            seen_unique.add(unique)

        mime = str(media.get('mime_type') or '').strip()
        fname = str(media.get('file_name') or '').strip()
        size_str = _fmt_bytes(media.get('file_size'))
        dur = media.get('duration')
        dur_str = f'{int(round(dur))}s' if isinstance(dur, (int, float)) and dur > 0 else ''

        if kind == 'document' and mime.startswith('image/'):
            label = 'image attached'
        elif kind == 'video_note':
            label = 'video note attached'
        else:
            label = f'{kind} attached'

        staged_path = _telegram_staged_path(payload, kind)
        if staged_path is not None:
            meta = ', '.join(p for p in (fname, mime, size_str, dur_str) if p)
            markers.append(f'[{label} ({meta}): {staged_path}]' if meta else f'[{label}: {staged_path}]')
            continue

        if kind == 'sticker':
            emoji = str(media.get('emoji') or '').strip()
            meta = ', '.join(p for p in (emoji, 'not downloaded') if p)
        else:
            meta = ', '.join(p for p in (fname, mime, size_str, dur_str, 'not downloaded') if p)
        markers.append(f'[{label} ({meta}): call {read_hint} for {kind} file_id, then telegram_download_file]')

    return markers


def brief(event, path, limit=DEFAULT_EVENT_CHARS, *, flags=None, job=None, burst=None, burst_seconds=None, truncate=None):
    payload = event.get('payload')
    voice = dictated_message(event) or (event.get('type') == 'words' and str(event.get('stream')).startswith('voice.')
             and event.get('publisher') == 'system')
    if truncate is None:
        truncate = not voice
    heading = None
    if event_display.job_id(event):
        heading, description = event_display.job_brief(event, job or {})
    elif event.get('type') == 'telegram.message' and isinstance(payload, dict) and isinstance(payload.get('message'), dict):
        message = payload['message']
        sender = message.get('from') if isinstance(message.get('from'), dict) else {}
        markers = _telegram_attachment_markers(payload, message, event)
        voice_marker = _telegram_voice_marker(payload, message, event)
        if voice_marker is not None:
            markers.append(voice_marker)
        body = message.get('text')
        if body is None:
            body = message.get('caption')
        if markers:
            prefix = '\n'.join(markers)
            body = f'{prefix}\n{body}' if (body and '\n' in prefix) else (f'{prefix} {body}' if body else prefix)
        elif body is None:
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
        preview = str(body)
        if truncate:
            words = preview.split()
            preview = (' '.join(words[:6]) + '...') if len(words) > 6 else ' '.join(words)
        description = ('Telegram delivery of ' + str(payload.get('method', 'message')) + telegram_id(result)
            + ': ' + preview)
        attempts = payload.get('attempts')
        if isinstance(attempts, int) and not isinstance(attempts, bool) and attempts > 1:
            description += f' [attempt {attempts}; earlier attempts may have been delivered too]'
    elif event.get('type') == 'context.refreshed' and isinstance(payload, dict):
        if isinstance(payload.get('handoff'), str):
            description = ('Context refreshed. Resume from this handoff: ' + payload['handoff']) if payload['handoff'] else 'Context reset.'
        else:
            cause = payload.get('cause') or 'refresh'
            summary = payload.get('handoff_summary') or 'no handoff summary'
            description = f'Context refreshed ({cause}): {summary}'
    elif (event.get('type') == 'message.sent'
          and (str(event.get('stream') or '').startswith('mailbox.') or event.get('stream') == 'user.messages')
          and isinstance(payload, dict)):
        reply_ref = payload.get('reply_to') or event.get('causation')
        body_text = payload.get('text') if isinstance(payload.get('text'), str) else ''
        attachments = payload.get('attachments') if isinstance(payload.get('attachments'), list) else []
        att_note = f' [{len(attachments)} attachment(s)]' if attachments else ''
        ref_note = f' (in reply to {reply_ref})' if isinstance(reply_ref, str) and reply_ref else ''
        description = f'Delivered to user{ref_note}{att_note}: {body_text}' if body_text else f'Delivered to user{ref_note}{att_note}'
    elif isinstance(payload, dict) and isinstance(payload.get('text'), str):
        from . import reply_tracking
        if reply_tracking.is_escalation_event(event) and isinstance(flags, dict) and flags.get('handled') is True:
            refs = [
                str(item.get('event_id') or item.get('message_id'))
                for item in reply_tracking.escalation_unhandled_items(event)
            ]
            ref_text = ', '.join(refs)
            description = (
                f'Resolved unhandled-message escalation (already handled: {ref_text}; no action needed).'
                if ref_text else
                'Resolved unhandled-message escalation (already handled; no action needed).'
            )
        else:
            description = payload['text']
        sender = event.get('publisher') or ''
        if (event.get('stream') == 'agent.messages' and sender.startswith('mailbox:')
                and payload.get('reply_via') == sender):
            if sender == 'mailbox:dashboard-chat' and payload.get('attachments'):
                for file in payload['attachments']:
                    description += (f"\n{file['name']} ({file['size']} bytes): read_attachment("
                                    f"event_id=\"{event['id']}\", id=\"{file['id']}\", destination=...)")
                    tr = file.get('transcription') if isinstance(file.get('transcription'), dict) else None
                    if tr:
                        if tr.get('status') == 'ok' and isinstance(tr.get('text'), str) and tr['text'].strip():
                            description += f"\nTranscription: {tr['text'].strip()}"
                        elif tr.get('status') == 'empty':
                            description += '\n(audio transcription: no speech detected)'
                        elif tr.get('status') == 'failed' and tr.get('error'):
                            description += f"\n(audio transcription failed: {tr['error']})"
            preview = payload.get('reply_preview')
            if isinstance(preview, dict) and payload.get('reply_to'):
                description += (f"\nIn reply to {preview.get('publisher')} ({payload['reply_to']}): "
                                f"{preview.get('snippet')}")
            if not (isinstance(flags, dict) and flags.get('handled') is True):
                eid = event.get('id')
                if eid:
                    hint = f'reply(message_ids=["{eid}"], text=...) or send_message(to="{sender}", reply_to="{eid}", text=...)'
                else:
                    hint = f'send_message(to="{sender}", text=...)'
                description = f'Reply here with {hint}. Message: ' + description
    elif isinstance(payload, dict) and payload.get('path'):
        description = str(payload['path'])
    else:
        description = event_display.fields(payload)
    description = description.strip() if '\n' in description else ' '.join(description.split())
    if truncate and len(description) > limit:
        description = description[:max(0,limit-3)] + '...' if limit>=3 else description[:limit]
    if burst is not None and burst.continues(event, burst_seconds, flags) and description:
        return description
    ref = event.get('seq') or event.get('id', '')
    flag_text = ''
    if isinstance(flags, dict) and flags:
        parts = [
            f"{k}={'true' if v is True else 'false' if v is False else v}"
            for k, v in sorted(flags.items())
            if v is not None
        ]
        if parts:
            flag_text = ' ' + ' '.join(parts)
    if voice:
        header = f"[#{ref} {occurrence_time(event)}{flag_text}] User (via voice transcription):"
    else:
        if heading is None:
            heading = f"{event.get('stream','')} {event.get('type','')}"
        header = f"[#{ref} {occurrence_time(event)} {heading} @{event.get('publisher') or 'cointos'}{flag_text}]"
    return header + ('\n' if '\n' in description else ' ') + description


def immediate_message(event):
    """Project an operator's !i immediate-injection prefix without changing the stored event."""
    if not isinstance(event, dict):
        return None
    event_type = event.get('type')
    publisher = event.get('publisher')
    payload = event.get('payload')
    if not isinstance(publisher, str) or not isinstance(payload, dict):
        return None
    if event_type == 'telegram.message' and publisher.startswith('source:'):
        if payload.get('route') != 'bound':
            return None
        message = payload.get('message')
        if not isinstance(message, dict):
            return None
        field = 'text' if message.get('text') is not None else 'caption'
        text = message.get(field)
        if not isinstance(text, str) or not text.startswith('!i'):
            return None
        clean = {**message, field: text[2:].lstrip()}
        # Telegram entity offsets count UTF-16 code units.
        entities = 'entities' if field == 'text' else 'caption_entities'
        if entities in message:
            shift = len(text) - len(clean[field])
            clean[entities] = []
            for entity in message[entities]:
                start = entity['offset'] - shift
                length = entity['length'] + min(0, start)
                if length > 0:
                    clean[entities].append({**entity, 'offset': max(0, start), 'length': length})
        return {**event, 'payload': {**payload, 'message': clean, 'event': clean}}
    if (
        event.get('stream') == 'agent.messages'
        and event_type == 'message.sent'
        and publisher.startswith('mailbox:')
        and payload.get('reply_via') == publisher
    ):
        text = payload.get('text')
        if not isinstance(text, str) or not text.startswith('!i'):
            return None
        return {**event, 'payload': {**payload, 'text': text[2:].lstrip()}}
    return None


def packet(directory, definition, events, current, global_tree=None, *, delivered_ids=None, event_flags=None, job_root=None, flag_identity=None, default_history=None):
    directory = register(directory, definition, global_tree)
    config, instructions = configuration(directory, global_tree)
    continuation = validate_continuation_seconds(config.get('continuation_seconds', DEFAULT_CONTINUATION_SECONDS))
    setting = policy(config.get('event_history', default_history))
    expected = {key: definition[key] for key in EXECUTION_BINDING_FIELDS if key in definition}
    actual = {key: config[key] for key in EXECUTION_BINDING_FIELDS if key in config}
    if actual != expected:
        raise ValueError('agent execution binding changed on disk; explicitly rebind it before delivery')
    if setting and callable(events):
        events = events(setting)
    candidates = selected([event for event in events if event['seq'] <= current['seq']], setting, delivered_ids=delivered_ids) if setting else []
    if not any(event['id'] == current['id'] for event in candidates):
        candidates.append(current)
    candidates.sort(key=lambda event: event['seq'])
    jobs = {}
    settings = {}
    burst = Burst()
    if job_root:
        with closing(dbs.reader(job_root)) as db:
            if flag_identity:
                from . import reply_tracking
                resolved_escalations = {
                    e['id'] for e in candidates
                    if e['id'] != current['id']
                    and reply_tracking.is_escalation_event(e)
                    and reply_tracking.escalation_resolved(db, flag_identity, e)
                }
                if resolved_escalations:
                    candidates = [e for e in candidates if e['id'] not in resolved_escalations]
            retained = window(candidates, setting) if setting else [current]
            # The wake's current event is never dropped, including trim==max_events.
            if not retained or retained[-1]['id'] != current['id']:
                retained = [event for event in retained if event['id'] != current['id']]
                retained.append(current)
            ids = {event_display.job_id(item) for item in retained if item.get('publisher') == 'runtime'} - {None}
            jobs = _by_ids(db, 'ephemera', ids)
            if flag_identity:
                from . import reply_tracking
                derived = conversation_reply_flags(db, flag_identity, retained)
                tracked_flags = reply_tracking.event_flags(db, flag_identity, retained)
                event_flags = {**derived, **tracked_flags, **(event_flags or {})}
            settings = display_settings(db, retained)
    else:
        retained = window(candidates, setting) if setting else [current]
        # The wake's current event is never dropped, including trim==max_events.
        if not retained or retained[-1]['id'] != current['id']:
            retained = [event for event in retained if event['id'] != current['id']]
            retained.append(current)
    messages = []
    for event in retained:
        event = immediate_message(event) or event
        path = directory / 'events' / (event['id'] + '.json')
        text = json.dumps(event, ensure_ascii=False, indent=2) + '\n'
        try:existing=path.read_text()
        except (OSError,UnicodeError):existing=None
        if existing != text:atomic(path,text)
        messages.append({'role': 'user', 'content': brief(event,path,
            (setting or {}).get('max_event_chars',DEFAULT_EVENT_CHARS),
            burst=burst, **settings.get(event.get('stream'), {}),
            flags=(event_flags or {}).get(event['id']), job=jobs.get(event_display.job_id(event)))})
    atomic(directory / 'context/window.json', json.dumps({'version': 1, 'policy': setting,
        'events': [event['id'] for event in retained]}, indent=2) + '\n')
    current_text = messages[-1]['content']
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
