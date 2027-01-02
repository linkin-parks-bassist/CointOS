"""Loopback operator projection over addressed events and the existing mailbox API."""
import asyncio
import contextlib
import json
import re
import socket
import struct
import tempfile
import wave
from pathlib import Path
from urllib.parse import quote, urlsplit

from aiohttp import web

from . import context_control, external_sessions, hub_labels, lifecycle, storage as dbs

MAILBOX = 'dashboard-chat'
ADDRESS = 'mailbox:' + MAILBOX
STREAM = 'mailbox.' + MAILBOX
HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
ASSETS = {'chat.webmanifest': 'application/manifest+json', 'chat-worker.js': 'text/javascript',
          'chat-192.png': 'image/png', 'chat-512.png': 'image/png'}


def asset(name):
    headers = dict(HEADERS)
    if name == 'chat-worker.js':
        headers['Service-Worker-Allowed'] = '/dashboard/chat'
    return web.Response(body=Path(__file__).with_name(name).read_bytes(),
                        content_type=ASSETS[name], headers=headers)


def tailscaled_peer(peer):
    """Match the peer to the daemon serving the system Tailscale LocalAPI."""
    def credentials(sock):
        return struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))

    try:
        pid, uid, _ = credentials(peer)
        if pid <= 0 or uid != 0:
            return False
        with socket.socket(socket.AF_UNIX) as daemon:
            daemon.settimeout(0.25)
            daemon.connect('/run/tailscale/tailscaled.sock')
            return credentials(daemon)[:2] == (pid, uid)
    except OSError:
        return False


def preview(request, config):
    """The Unix listener must never fall through to the dashboard or admin API."""
    peer = request.transport.get_extra_info('socket')
    if peer.family != socket.AF_UNIX:
        return False
    if request.path != '/dashboard/chat' and not request.path.startswith('/dashboard/chat/'):
        raise web.HTTPNotFound()
    settings = config.get('chat_preview') or {}
    host, login = settings.get('host'), settings.get('login')
    # Serve replaces client identity headers and rewrites Host for Unix backends.
    headers = request.headers
    if (not host or not login or not tailscaled_peer(peer)
            or 'Tailscale-Funnel-Request' in headers
            or headers.getall('Tailscale-User-Login', []) != [login]
            or headers.getall('X-Forwarded-Host', []) != [host]
            or headers.getall('X-Forwarded-Proto', []) != ['https']
            or (request.method != 'GET' and headers.getall('Origin', []) != ['https://' + host])):
        raise web.HTTPForbidden(text='Chat preview unavailable')
    return True


def restrict(request):
    if request.remote not in ('127.0.0.1', '::1') or urlsplit('//' + request.host).hostname not in (
            '127.0.0.1', '::1', 'localhost'):
        raise web.HTTPForbidden(text='Chat is loopback only')
    if request.method == 'POST' and request.headers.get('Origin') != request.scheme + '://' + request.host:
        raise web.HTTPForbidden(text='Chat origin mismatch')


def page(template="chat.html"):
    return web.Response(text=Path(__file__).with_name(template).read_text(), content_type='text/html',
                        headers={**HEADERS, 'Content-Security-Policy': "default-src 'none'; script-src 'unsafe-inline'; "
                                 "manifest-src 'self'; worker-src 'self'; img-src 'self'; media-src 'self'; "
                                 "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})


def hub_app(root, action):
    folder = Path(root) / 'hub-app'
    apk = folder / 'app-debug.apk'
    try:
        manifest = json.loads((folder / 'version.json').read_text())
        if apk.stat().st_size != manifest['size']:
            raise web.HTTPNotFound()
    except (FileNotFoundError, json.JSONDecodeError, KeyError):
        raise web.HTTPNotFound()
    if action == 'version':
        return web.json_response(manifest, headers=HEADERS)
    return web.FileResponse(apk, headers={
        **HEADERS, 'Content-Type': 'application/vnd.android.package-archive',
        'Content-Disposition': 'attachment; filename="app-debug.apk"'})


def _phase_sources(root):
    live, phases = {}, {}
    with contextlib.closing(dbs.reader(root)) as db:
        for row in db.execute("""SELECT id, kind, json_extract(body,'$.instance') AS instance,
                json_extract(body,'$.origin') AS origin FROM objects
                WHERE kind IN ('identities','ephemera')
                AND json_extract(body,'$.state') IN ('active','running','queued','waiting')
                AND json_extract(body,'$.successor') IS NULL
                AND json_extract(body,'$.driver') IS NOT 'external'"""):
            owner = row['instance'] or row['id']
            address = row['origin'] or row['id']
            key = context_control.key(dict(row) if row['kind'] == 'identities' else {}, owner)
            if context_control.holds(dbs.get(db, 'context_controls', key), owner):
                phases[address] = 'refreshing_context'
            else:
                live[owner] = address
    return live, phases


async def phases(service, runtime):
    """Runtime-only changes need not publish a chat event. Share one batch per sample."""
    live, result = await asyncio.to_thread(_phase_sources, service['root'])
    if live:
        try:
            summaries = await asyncio.wait_for(runtime(service, 'execution-summaries', {'ids': list(live)}), 2)
        except (OSError, ValueError, TimeoutError):
            summaries = {}
        for owner, address in live.items():
            result[address] = summaries.get(owner, {}).get('phase') or 'unknown'
    return result


def agents(root):
    with contextlib.closing(dbs.reader(root)) as db:
        rows = db.execute("""SELECT kind, id, json_extract(body,'$.name') AS name,
            json_extract(body,'$.title') AS title, json_extract(body,'$.driver') AS driver,
            json_extract(body,'$.pid') AS pid, json_extract(body,'$.state') AS state, json_extract(body,'$.parent') AS owner,
            json_extract(body,'$.parent_job') AS parent_job, json_extract(body,'$.origin') AS origin,
            json_extract(body,'$.successor') AS successor FROM objects
            WHERE kind IN ('identities','ephemera') ORDER BY kind DESC, id""").fetchall()
    origins = {row['id']: row['origin'] or row['id'] for row in rows}
    labels = hub_labels.labels(root, 'agents')
    result = []
    for row in rows:
        if row['state'] == 'deleted' or row['successor']:
            continue
        parent = origins.get(row['parent_job'], row['owner']) if row['kind'] == 'ephemera' else None
        state = row['state']
        if row['driver'] == 'external' and state == 'active' and not external_sessions.is_alive(dict(row)):
            state = 'offline'
        archived = row['kind'] == 'ephemera' and state not in (
            None, 'active', 'running', 'queued', 'creating', 'paused', 'held', 'stopped', 'waiting')
        result.append({'title': labels.get(origins[row['id']], row['title']), 'archived': archived,
                       'temporary': row['kind'] == 'ephemera',
                       'id': origins[row['id']], 'name': row['name'] or origins[row['id']],
                       'parent': parent, 'state': state})
    return result


def target(db, address):
    agent = dbs.get(db, 'identities', address)
    if agent is None:
        agent = lifecycle.current_job(db, dbs.require(db, 'ephemera', address))
    if agent.get('state') == 'deleted':
        raise ValueError('Agent was deleted')
    return agent


ATTACHMENTS = '/dashboard/chat/attachments/'


def readable(value):
    if isinstance(value, dict):
        return '\n'.join(f"{str(k).replace('_', ' ').capitalize()}: {readable(v)}" for k, v in value.items())
    if isinstance(value, list):
        return '\n'.join('• ' + readable(v) for v in value)
    return str(value) if value is not None else 'None'


async def transcript(service, runtime, address, before=None, *, browser=False, full=False):
    """Page backwards through one retained execution; reasoning exports as Thinking text."""
    from . import transcript_cli, transcript_tail
    with contextlib.closing(dbs.reader(service['root'])) as db:
        agent = target(db, address)
        if agent.get('driver') == 'external':
            raise web.HTTPNotFound()
        execution = agent.get('instance') or agent['id']
    tail = transcript_tail.watch(service, execution) if before is None else None
    try:
        route = f'instances/{execution}/transcript' + ('?live=1' if full else '')
        revision = tail.tool_revision if tail else None
        snapshot = await runtime(service, route)
        if full and tail and revision != tail.tool_revision:
            snapshot = await runtime(service, route)
    except ValueError as error:
        if str(error).startswith('HTTP 404'):
            raise web.HTTPNotFound() from None
        raise web.HTTPServiceUnavailable() from None
    data = (snapshot.get('data') or snapshot) if isinstance(snapshot, dict) else snapshot
    messages = transcript_cli._unwrap_messages(data)
    if tail:
        tail.overlay(messages)
    end = len(messages) if before is None else min(len(messages), max(0, int(before)))
    start = max(0, end - 30)
    if full:
        from cointos_scheduler import client
        return web.json_response(client.transcript_page(execution, messages, start, end), headers=HEADERS)
    page = [transcript_cli._normalize_message(messages[i], i) for i in range(start, end)]
    if browser:
        for message in page:
            message['parts'] = [p for p in message['parts'] if p['type'] in
                                ('text', 'file', 'tool', 'reasoning', 'thinking')]
        return web.json_response({'execution': execution, 'before': start, 'total': len(messages),
                                  'name': agent.get('name') or agent.get('title') or address,
                                  'messages': page}, headers=HEADERS)
    rows = []
    for message in page:
        rows.append({'label': message['role'], 'text': message['created'] or ''})
        for part in message['parts']:
            kind = part['type']
            if kind in ('reasoning', 'thinking'):
                rows.append({'label': 'Thinking', 'text': part.get('text') or ''})
            elif kind == 'tool':
                rows.append({'label': f"{part['name']} · {part['status']}", 'text': part['title'] or ''})
                for field in ('input', 'output', 'error'):
                    if part[field] is not None:
                        rows.append({'label': field, 'text': readable(part[field])})
            elif kind in ('text', 'file'):
                rows.append({'label': kind, 'text': part.get('text', part.get('filename'))})
    return web.json_response({'execution': execution, 'before': start, 'total': len(messages),
                              'rows': rows}, headers=HEADERS)


def download(root, key):
    from . import chat_media
    info = chat_media.download_info(root, key)
    return web.FileResponse(Path(root) / 'chat-attachments' / key, headers={
        **HEADERS, 'Content-Type': 'application/octet-stream', 'X-Content-Type-Options': 'nosniff',
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(info['name'], safe='')})


ATTACHMENT_REF = re.compile(r'(?<![\w/])' + ATTACHMENTS + r'([0-9a-f]{32})(?![\w/])')


def _telegram_staged_path(payload, kind):
    staged = payload.get('staged_attachments')
    if isinstance(staged, list):
        for item in staged:
            if isinstance(item, dict) and item.get('kind') == kind:
                raw_path = item.get('path')
                if isinstance(raw_path, str) and raw_path.strip():
                    return raw_path.strip()
    return None


def _telegram_attachments(payload, message):
    if not isinstance(message, dict):
        return []
    payload = payload if isinstance(payload, dict) else {}
    vt = payload.get('voice_transcription') if isinstance(payload.get('voice_transcription'), dict) else None
    attachments = []

    photos = message.get('photo')
    if isinstance(photos, list):
        candidates = [p for p in photos if isinstance(p, dict)]
        if candidates:
            largest = max(
                candidates,
                key=lambda p: (
                    p.get('file_size') or 0,
                    (p.get('width') or 0) * (p.get('height') or 0),
                ),
            )
            desc = {'kind': 'photo', 'source': 'telegram', 'name': 'photo.jpg', 'mime': 'image/jpeg'}
            if largest.get('file_id'):
                desc['file_id'] = largest['file_id']
            if largest.get('file_unique_id'):
                desc['file_unique_id'] = largest['file_unique_id']
            if isinstance(largest.get('file_size'), int):
                desc['size'] = largest['file_size']
            if isinstance(largest.get('width'), int):
                desc['width'] = largest['width']
            if isinstance(largest.get('height'), int):
                desc['height'] = largest['height']
            staged_path = _telegram_staged_path(payload, 'photo')
            if staged_path:
                desc['staged_path'] = staged_path
            attachments.append(desc)

    default_names = {'document': 'document', 'voice': 'voice.ogg', 'audio': 'audio', 'video': 'video'}
    for kind in ('document', 'voice', 'audio', 'video'):
        media = message.get(kind)
        if not isinstance(media, dict) or not media:
            continue
        file_name = media.get('file_name')
        title = media.get('title')
        name = (file_name.strip() if isinstance(file_name, str) and file_name.strip()
                else title.strip() if kind == 'audio' and isinstance(title, str) and title.strip()
                else default_names[kind])
        desc = {'kind': kind, 'source': 'telegram', 'name': name}
        if media.get('file_id'):
            desc['file_id'] = media['file_id']
        if media.get('file_unique_id'):
            desc['file_unique_id'] = media['file_unique_id']
        mime = media.get('mime_type')
        if isinstance(mime, str) and mime.strip():
            desc['mime'] = mime.strip()
        elif kind == 'voice':
            desc['mime'] = 'audio/ogg'
        if isinstance(media.get('file_size'), int):
            desc['size'] = media['file_size']
        if isinstance(media.get('duration'), (int, float)) and not isinstance(media.get('duration'), bool):
            desc['duration'] = media['duration']
        if isinstance(media.get('width'), int):
            desc['width'] = media['width']
        if isinstance(media.get('height'), int):
            desc['height'] = media['height']
        if kind == 'audio':
            if isinstance(title, str) and title.strip():
                desc['title'] = title.strip()
            performer = media.get('performer')
            if isinstance(performer, str) and performer.strip():
                desc['performer'] = performer.strip()
        staged_path = _telegram_staged_path(payload, kind)
        if not staged_path and kind in ('voice', 'audio') and isinstance(vt, dict):
            raw_path = vt.get('path')
            if isinstance(raw_path, str) and raw_path.strip():
                staged_path = raw_path.strip()
        if staged_path:
            desc['staged_path'] = staged_path
        if kind in ('voice', 'audio') and isinstance(vt, dict) and vt.get('status') == 'ok' and isinstance(vt.get('text'), str):
            desc['transcription'] = vt['text']
        attachments.append(desc)

    return attachments


def _telegram_reply(db, origin, tg_msg):
    if not isinstance(tg_msg, dict):
        return None, None
    replied = tg_msg.get('reply_to_message')
    if not isinstance(replied, dict):
        return None, None
    reply_to = None
    reply_mid = replied.get('message_id')
    if isinstance(reply_mid, int) and not isinstance(reply_mid, bool):
        state = dbs.get(db, 'telegram_reply_state', f'{origin}:{reply_mid}')
        if isinstance(state, dict) and isinstance(state.get('event_id'), str) and state['event_id']:
            reply_to = state['event_id']
        else:
            reply_to = f'telegram:{reply_mid}'
    quote = tg_msg.get('quote')
    quoted_text = quote.get('text') if isinstance(quote, dict) and isinstance(quote.get('text'), str) else None
    raw_text = quoted_text or replied.get('text') or replied.get('caption') or ''
    line = ' '.join(str(raw_text).split()) or '[Attachment]'
    sender = replied.get('from') if isinstance(replied.get('from'), dict) else {}
    publisher = origin if sender.get('is_bot') else ADDRESS
    preview = {
        'publisher': publisher,
        'snippet': line[:160] + ('…' if len(line) > 160 else ''),
    }
    files = _telegram_attachments({}, replied)
    if files:
        preview['attachments'] = files
    return reply_to, preview


def _row_payload(row):
    raw = row['tg_payload'] if 'tg_payload' in row.keys() else None
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _row_attachments(db, row):
    from . import chat_media
    payload = _row_payload(row)
    if payload is not None:
        return _telegram_attachments(payload, payload.get('message'))
    return chat_media.files(db, row)


def project_message(db, row):
    message = dict(row, mine=row['publisher'] in (ADDRESS, 'dashboard'),
                   to_chat=row['recipient'] in (ADDRESS, 'user'))
    if message.pop('dictated', False):
        message['dictated'] = True
    if message.pop('alarm', False):
        message['alarm'] = True
    else:
        message.pop('alarm_title', None)
    if message.get('alarm_title') is None:
        message.pop('alarm_title', None)
    message.pop('refs', None)
    message.pop('tg_payload', None)
    handled = message.pop('handled', None)
    if handled is not None:
        message['handled'] = bool(handled)
    payload = _row_payload(row)
    if payload is not None:
        reply_to, reply_preview = _telegram_reply(db, row['recipient'], payload.get('message'))
        if reply_to is not None:
            message['reply_to'] = reply_to
        if reply_preview is not None:
            message['reply_preview'] = reply_preview
    files = _row_attachments(db, row)
    if files:
        message['attachments'] = files
    return message


MAX_DICTATION_BYTES = 16000 * 2 * 30 * 60  # 30 minutes of mono PCM16


async def dictate(request):
    from .local_asr import transcribe_audio

    if request.content_type != 'audio/pcm':
        raise web.HTTPUnsupportedMediaType()
    # Only the host supplies the WAV header and path. Close the file to finalize
    # its frame count before the local transcription service opens it.
    with tempfile.TemporaryDirectory(prefix='hub-dictation-') as folder:
        path = Path(folder) / 'speech.wav'
        size = 0
        with wave.open(str(path), 'wb') as audio:
            audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            async for chunk in request.content.iter_chunked(65536):
                size += len(chunk)
                if size > MAX_DICTATION_BYTES:
                    raise web.HTTPRequestEntityTooLarge(max_size=MAX_DICTATION_BYTES, actual_size=size)
                await asyncio.to_thread(audio.writeframesraw, chunk)
        if not size or size % 2:
            raise web.HTTPBadRequest()
        result = await asyncio.to_thread(transcribe_audio, path, timeout=120)
    if result['status'] != 'ok':
        raise web.HTTPServiceUnavailable()
    return web.json_response({'text': result['text']}, headers=HEADERS)


def inbox(root, after, since, station=None):
    """One bounded page across chats. Use the same event sequence as history.

    When `station` is supplied, non-alarm messages are omitted unless that
    station is active. The cursor still advances to the event head so
    switching back does not replay suppressed notifications.
    """
    from . import interaction_station
    record = interaction_station.current(root) if station else None
    alarm_only = bool(station) and not interaction_station.allows(record, station)
    with contextlib.closing(dbs.reader(root)) as db:
        db.execute('BEGIN')
        head = db.execute('SELECT coalesce(max(seq),0) FROM events').fetchone()[0]
        alarm_filter = " AND coalesce(json_extract(e.payload,'$.alarm'),0) != 0" if alarm_only else ''
        rows = db.execute(f"""SELECT e.seq, e.at, substr(json_extract(e.payload,'$.text'),1,400) AS text,
                coalesce(json_extract(o.body,'$.origin'),o.id) AS agent,
                coalesce(json_extract(o.body,'$.name'),o.id) AS name,
                coalesce(json_extract(e.payload,'$.alarm'),0) AS alarm,
                json_extract(e.payload,'$.alarm_title') AS alarm_title
            FROM events e JOIN objects o ON o.id=e.publisher AND o.kind IN ('identities','ephemera')
            WHERE e.seq>? AND e.at>=? AND e.type='message.sent'
              AND e.stream IN ('user.messages', ?) AND json_extract(e.payload,'$.to') IN ('user',?)
              AND json_type(e.payload,'$.text')='text'
              AND coalesce(json_extract(o.body,'$.state'),'')!='deleted' {alarm_filter}
            ORDER BY e.seq LIMIT 101""", (after, since, STREAM, ADDRESS)).fetchall()
        return {'cursor': rows[99]['seq'] if len(rows) > 100 else head,
                'messages': [dict(row) for row in rows[:100]]}


def history(root, address, after, before=None, *, user_only=False):
    """Newest 100 addressed events inside exclusive bounds, oldest first."""
    if before is not None and not 0 <= before < 2**63:
        raise ValueError('Invalid before cursor')
    bounds = 'seq>?' if before is None else 'seq>? AND seq<?'
    cursors = (after,) if before is None else (after, before)
    with contextlib.closing(dbs.reader(root)) as db:
        rows = _thread_rows(db, address, bounds, cursors, user_only=user_only)
        messages = [project_message(db, row) for row in reversed(rows)]
        previews = _reply_previews(db, address, {m['reply_to'] for m in messages if m['reply_to']},
                                   include_files=True, user_only=user_only)
        for message in messages:
            if message['reply_to'] in previews:
                message['reply_preview'] = previews[message['reply_to']]
        return messages


def _thread_rows(db, address, bounds, cursors, *, user_only=False):
    # Use exactly the same visibility rules for pages and out-of-window reply targets.
    agent = target(db, address)
    origin = agent.get('origin') or agent['id']
    aliases = [row[0] for row in db.execute("""SELECT id FROM objects WHERE kind='ephemera'
               AND json_extract(body,'$.origin')=?""", (origin,))] + [origin]
    marks = ','.join('?' for _ in aliases)
    if user_only:
        scope = (
            f"((publisher IN ({marks}) AND json_extract(payload,'$.to') IN (?, 'user', 'dashboard'))"
            f" OR (publisher IN (?, 'dashboard') AND json_extract(payload,'$.to') IN ({marks})))"
        )
        scope_args = (*aliases, ADDRESS, ADDRESS, *aliases)
    else:
        # Replies addressed to workers belong on the worker page, not the
        # sender's owner timeline. Filter before LIMIT so paging stays complete.
        scope = (
            f"(publisher IN ({marks}) OR json_extract(payload,'$.to') IN ({marks}))"
            f" AND NOT (stream='agent.messages' AND json_type(payload,'$.reply_to') IS 'text'"
            f" AND json_extract(payload,'$.to') NOT IN ({marks})"
            f" AND EXISTS (SELECT 1 FROM objects w WHERE w.kind='ephemera' AND w.id=json_extract(e.payload,'$.to')))"
        )
        scope_args = (*aliases, *aliases, *aliases)
    # The reply tracker binds each accepted Telegram update to its actual
    # identity. Never infer ownership from a bot name or a raw update.
    return db.execute(f"""SELECT e.id, e.seq, e.at, e.publisher, json_extract(e.payload,'$.to') AS recipient,
        json_extract(e.payload,'$.text') AS text,
        CASE WHEN json_type(e.payload,'$.attachments')='array' THEN json_extract(e.payload,'$.attachments') END AS refs,
        CASE WHEN json_type(e.payload,'$.reply_to')='text' THEN json_extract(e.payload,'$.reply_to') END AS reply_to,
        json_type(e.payload,'$.dictated')='true' AS dictated,
        coalesce(json_extract(e.payload,'$.alarm'),0) AS alarm,
        json_extract(e.payload,'$.alarm_title') AS alarm_title, NULL AS tg_payload,
        CASE WHEN t.id IS NOT NULL THEN (json_extract(t.body,'$.handled_at') IS NOT NULL) END AS handled
        FROM events e
        LEFT JOIN objects t ON t.kind='telegram_reply_state'
            AND t.id=json_extract(e.payload,'$.to') || ':' || e.id
            AND json_extract(t.body,'$.event_id')=e.id
        WHERE {bounds} AND e.type='message.sent'
        AND e.stream IN ('agent.messages', 'user.messages', ?) AND json_type(e.payload,'$.text')='text'
        AND {scope}
        UNION ALL
        SELECT e.id, e.seq, e.at, ?, ?, coalesce(json_extract(e.payload,'$.message.text'),
            json_extract(e.payload,'$.message.caption'), '[Attachment]'), NULL, NULL,
            NULL, 0, NULL, e.payload,
            (json_extract(t.body,'$.handled_at') IS NOT NULL)
        FROM events e JOIN objects t ON t.kind='telegram_reply_state'
            AND t.id=? || ':' || json_extract(e.payload,'$.message.message_id')
            AND json_extract(t.body,'$.event_id')=e.id
        WHERE {bounds} AND e.type='telegram.message' AND json_extract(e.payload,'$.route')='bound'
        ORDER BY seq DESC LIMIT 100""",
        (*cursors, STREAM, *scope_args, ADDRESS, origin, origin, *cursors)).fetchall()


def _reply_previews(db, address, ids, *, include_files=False, user_only=False):
    if not ids:
        return {}
    marks = ','.join('?' for _ in ids)
    rows = _thread_rows(db, address, f'e.id IN ({marks})', tuple(ids), user_only=user_only)
    previews = {}
    for row in rows:
        files = _row_attachments(db, row)
        text = row['text']
        for file in files:
            if file.get('url'):
                text = text.replace(file['url'], '')
        line = ' '.join(text.split()) or '[Attachment]'
        previews[row['id']] = {'publisher': row['publisher'],
                               'snippet': line[:160] + ('…' if len(line) > 160 else '')}
        if include_files and files:
            previews[row['id']]['attachments'] = files
    return previews


async def frames(service, router, address, *, include_roster=True, user_only=False):
    """Subscribe before reading so commits during a snapshot also wake us.

    Reconnection starts with the complete visible window. Heartbeats only
    check the transport; they never trigger a database read.
    """
    previous, cursor = None, 0
    with router.subscribe(wildcard=True) as changed:
        while not service.get('closing'):
            changed.clear()
            roster = await asyncio.to_thread(agents, service['root'])
            missing = address and not any(a['id'] == address for a in roster)
            messages = []
            if address and not missing:
                try:
                    messages = await asyncio.to_thread(history, service['root'], address, cursor, user_only=user_only)
                except (KeyError, ValueError):
                    # Expiry can commit between the roster and history reads.
                    roster = await asyncio.to_thread(agents, service['root'])
                    if any(a['id'] == address for a in roster):
                        raise
                    missing = True
            if missing:
                # A reconnecting browser may still display the expired window.
                if previous is None and not include_roster:
                    raise web.HTTPNotFound()
                yield b'event: removed\ndata: {}\n\n'
                break
            if previous is None or (include_roster and roster != previous) or messages:
                update = {'messages': messages, 'reset': previous is None}
                if include_roster and roster != previous:
                    update['agents'] = roster
                if messages:
                    cursor = messages[-1]['seq']
                yield ('data: ' + json.dumps(update) + '\n\n').encode()
                previous = roster
            while not service.get('closing') and not await router.wait(changed, timeout=8):
                yield b': keepalive\n\n'


async def stream(request, service, router, address, *, user_only=True):
    response = web.StreamResponse(headers={**HEADERS, 'Content-Type': 'text/event-stream'})
    async with contextlib.aclosing(frames(service, router, address, user_only=user_only)) as updates:
        try:
            async for frame in updates:
                if request.transport is None:
                    break
                if not response.prepared:
                    await response.prepare(request)
                await response.write(frame)
        except ConnectionError:
            pass
    return response


REPLY_FIRST_DIRECTIVE = (
    '[ACTION REQUIRED — REPLY FIRST] Before any other tool call, call '
    'reply({"message_ids": [{id_json}], "text": "..."}) to acknowledge or answer '
    '(or text="" only if already answered). Then: delegate multi-step work via '
    'spawn_ephemeral; the turn-end maintenance pass records durable facts.'
)


REPLY_FIRST_COOLDOWN_SECONDS = 300.0


def ensure_mailbox(db):
    if not dbs.get(db, 'mailboxes', MAILBOX):
        if dbs.get(db, 'streams', STREAM):
            raise ValueError('Chat mailbox stream already in use')
        dbs.put(db, 'mailboxes', MAILBOX, {'id': MAILBOX})
        dbs.put(db, 'streams', STREAM, {
            'id': STREAM,
            'delivery_directive': REPLY_FIRST_DIRECTIVE,
            'delivery_directive_cooldown_seconds': REPLY_FIRST_COOLDOWN_SECONDS,
        })


def prepare_message(db, body):
    recipient = target(db, body['to'])
    payload = {'to': recipient['id'], 'text': body['text'], 'reply_via': ADDRESS}
    if body.get('dictated') is True:
        payload['dictated'] = True
        if isinstance(body.get('recording'), str) and body['recording']:
            payload['recording'] = body['recording']
    reply_to = body.get('reply_to')
    if reply_to is not None:
        if not isinstance(reply_to, str) or not reply_to:
            raise ValueError('Invalid reply reference')
        preview = _reply_previews(db, body['to'], {reply_to}).get(reply_to)
        if not preview:
            raise ValueError('Reply target is not in this conversation')
        payload.update(reply_to=reply_to, reply_preview=preview)
    return payload
