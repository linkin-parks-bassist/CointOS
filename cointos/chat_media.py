"""Immutable Hub originals. The existing event store owns publication and file membership."""
import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
import uuid

from aiohttp import web

from . import chat, chat_files, disclosure, storage as dbs

KIND = 'chat_attachment'
BLOCK = 256 * 1024
KEY = re.compile('[0-9a-f]{32}')


def origin(db, address):
    job = dbs.get(db, 'ephemera', address)
    return (job or {}).get('origin') or address


def mime(header):
    # Never trust a suffix or caller MIME. Hub also validates dimensions and decoding.
    for signature, kind in ((b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'),
                            (b'%PDF-', 'application/pdf'), (b'GIF87a', 'image/gif'), (b'GIF89a', 'image/gif'),
                            (b'OggS', 'audio/ogg'), (b'fLaC', 'audio/flac'), (b'ID3', 'audio/mpeg')):
        if header.startswith(signature):
            return kind
    if header[:4] == b'RIFF' and header[8:12] == b'WEBP':
        return 'image/webp'
    if header[:4] == b'RIFF' and header[8:12] == b'WAVE':
        return 'audio/wav'
    if header[:2] in (b'\xff\xfb', b'\xff\xf3', b'\xff\xf2'):
        return 'audio/mpeg'
    if header[4:8] == b'ftyp' and header[8:12] in (b'M4A ', b'M4B ', b'mp42', b'isom'):
        return 'audio/mp4'
    return 'application/octet-stream'


_AUDIO_EXTS = frozenset({'.ogg', '.oga', '.opus', '.wav', '.mp3', '.m4a', '.flac', '.aac'})


def _is_audio_attachment(info):
    kind = str(info.get('mime') or '').lower()
    if kind.startswith('audio/'):
        return True
    name = str(info.get('name') or '')
    return kind == 'application/octet-stream' and Path(name).suffix.lower() in _AUDIO_EXTS


class Snapshot:
    def __init__(self, service, name, previous=0):
        if (not name or name in ('.', '..') or len(name.encode()) > 255
                or re.search(r'[/\\\x00-\x1f\x7f-\x9f]', name)):
            raise ValueError('Invalid file name')
        self.folder = Path(service['root']) / 'chat-attachments'
        self.folder.mkdir(mode=0o700, exist_ok=True)
        config = service['config']
        self.limit = min(config.get('chat_file_bytes', 256 << 20),
                         config.get('chat_message_bytes', 512 << 20) - previous)
        self.reserve = config.get('chat_reserve_bytes', 256 << 20)
        self.key = uuid.uuid4().hex
        self.path = self.folder / self.key
        self.temp = self.path.with_suffix('.part')
        self.name = name
        self.size = 0
        self.header = b''
        self.digest = hashlib.sha256()

    def write(self, out, chunk):
        self.size += len(chunk)
        if self.size > self.limit or shutil.disk_usage(self.folder).free < self.reserve + len(chunk):
            raise ValueError('Chat attachment exceeds byte limit or available disk space')
        self.header += chunk[:12 - len(self.header)]
        self.digest.update(chunk)
        out.write(chunk)

    def finish(self, out):
        out.flush()
        os.fsync(out.fileno())
        self.temp.replace(self.path)
        return dict(id=self.key, name=self.name, url=chat.ATTACHMENTS + self.key, size=self.size,
                    sha256=self.digest.hexdigest(), mime=mime(self.header))

    def discard(self):
        self.temp.unlink(missing_ok=True)
        self.path.unlink(missing_ok=True)


def stage(root, info, address, operation):
    with dbs.transaction(root) as db:
        scope = origin(db, chat.target(db, address)['id']) if address else None
        lookup = dbs.digest([chat.ADDRESS, operation]) if operation else None
        if lookup:
            previous = dbs.get(db, 'chat_upload', lookup)
            if previous:
                record = dbs.require(db, KIND, previous['id'])
                if previous['scope'] != scope or any(record['info'][k] != info[k] for k in ('sha256', 'name')):
                    raise ValueError('Upload ID reused with different content')
                return record['info']
            dbs.put(db, 'chat_upload', lookup, {'id': info['id'], 'scope': scope})
        dbs.put(db, KIND, info['id'], dict(info=info, owner=chat.ADDRESS, scope=scope,
                                         upload=lookup, created=time.time(), events=[]))
        return info


async def upload(request, service):
    snap = Snapshot(service, request.query.get('name', ''))
    keep = False
    try:
        with snap.temp.open('xb') as out:
            async for chunk in request.content.iter_chunked(BLOCK):
                await asyncio.to_thread(snap.write, out, chunk)
            info = await asyncio.to_thread(snap.finish, out)
        stored = stage(service['root'], info, request.query.get('to'), request.query.get('id'))
        keep = stored == info
        return web.json_response(stored, headers=chat.HEADERS)
    except OSError as exc:
        raise ValueError('Cannot stage attachment: ' + exc.strerror) from exc
    finally:
        if not keep:
            snap.discard()


def markers(text):
    return dict.fromkeys(chat.ATTACHMENT_REF.findall(text))


def visible(db, record):
    for event_id in record['events']:
        try:
            thread = record.get('legacy', {}).get(event_id, record['thread'])
            if chat._thread_rows(db, thread, 'e.id=?', (event_id,)):
                return True
        except (KeyError, ValueError):
            continue
    return False


def download_info(root, key):
    if KEY.fullmatch(key):
        with contextlib.closing(dbs.reader(root)) as db:
            record = dbs.get(db, KIND, key)
            if record and visible(db, record):
                return record['info']
    raise web.HTTPNotFound()


def files(db, row):
    refs = json.loads(row['refs'] or '[]')
    keys = [item.get('id') for item in refs if isinstance(item, dict)] if isinstance(refs, list) else []
    keys.extend(markers(row['text']))
    return [record['info'] for key in dict.fromkeys(k for k in keys if isinstance(k, str))
            if (record := dbs.get(db, KIND, key)) and row['id'] in record['events']]


def replay(db, sender, body, legacy):
    owner = origin(db, sender)
    op = 'hub:' + dbs.digest([owner, body['id']])
    fields = [origin(db, body['to']), body['text'], body.get('reply_to'), body.get('attachments', [])]
    if sender == chat.ADDRESS and body.get('dictated') is True:
        fields.append('dictated')  # Preserve existing typed-message replay hashes.
        if isinstance(body.get('recording'), str) and body['recording']:
            fields.append(body['recording'])
    shape = dbs.digest(fields)
    row = db.execute('SELECT * FROM events WHERE operation=?', (op,)).fetchone()
    if row:
        event = dbs.event(row)
        if (dbs.get(db, 'chat_request', event['id']) or {}).get('shape') != shape:
            raise ValueError('Message ID reused with different content')
        return op, shape, event
    prior = legacy(db, sender, body)
    if not prior and db.execute('SELECT 1 FROM events WHERE operation=? AND publisher=? AND stream=?',
                                (body['id'], sender, 'agent.messages' if sender == chat.ADDRESS else chat.STREAM)).fetchone():
        raise ValueError('Message ID reused with different content')
    if prior and body.get('attachments'):
        raise ValueError('Message ID reused with different content')
    return op, shape, prior


def send(service, sender, body, binding, sender_name, publish_tx, legacy):
    """Copy outside the writer lock. A racing loser discards its private snapshots."""
    root = service['root']
    inbound = sender == chat.ADDRESS
    refs = body.get('attachments', [])
    if not isinstance(refs, list) or not isinstance(body['text'], str) or (not refs and not body['text'].strip()):
        raise ValueError('Message text or attachments required')
    if not isinstance(body['id'], str) or not body['id']:
        raise ValueError('Message ID required')
    with contextlib.closing(dbs.reader(root)) as db:
        _, _, prior = replay(db, sender, body, legacy)
        if prior:
            return prior
    snapshots, imported, keys = [], {}, []
    total = 0
    try:
        for ref in refs:
            if not isinstance(ref, dict) or len(ref) != 1:
                raise ValueError('Expected one attachment path or id')
            if isinstance(ref.get('id'), str) and KEY.fullmatch(ref['id']):
                keys.append(ref['id'])
            elif not inbound and isinstance(ref.get('path'), str):
                with chat_files.open_source(service, binding, ref['path']) as source:
                    snap = Snapshot(service, Path(ref['path']).name, total)
                    snapshots.append(snap)
                    with snap.temp.open('xb') as out:
                        while chunk := source.read(BLOCK):
                            snap.write(out, chunk)
                        imported[snap.key] = snap.finish(out)
                    total += snap.size
                    keys.append(snap.key)
            else:
                raise ValueError('Invalid attachment reference')
        transcriptions = {}
        if inbound:
            probe_keys = list(keys)
            for key in markers(body['text']):
                if key not in probe_keys:
                    probe_keys.append(key)
            if probe_keys:
                audio_targets = []
                with contextlib.closing(dbs.reader(root)) as db:
                    for key in probe_keys:
                        record = dbs.get(db, KIND, key)
                        if record and not record['events'] and _is_audio_attachment(record['info']):
                            audio_targets.append((key, root / 'chat-attachments' / key))
                if audio_targets:
                    from . import local_asr
                    for key, path in audio_targets:
                        try:
                            transcriptions[key] = local_asr.transcribe_audio(path)
                        except Exception as exc:
                            transcriptions[key] = {'status': 'failed', 'error': str(exc)}
        with dbs.transaction(root) as db:
            operation, shape, prior = replay(db, sender, body, legacy)
            if prior:
                return prior
            owner, scope = origin(db, sender), origin(db, body['to'])
            thread = scope if inbound else owner
            chat.ensure_mailbox(db)
            if inbound:
                payload = chat.prepare_message(db, body)
                # Older clients include their staged URL in the text.
                for key in markers(body['text']):
                    record = dbs.get(db, KIND, key)
                    if record and not record['events'] and key not in keys:
                        keys.append(key)
            else:
                chat.target(db, sender)
                payload = dict(to=chat.ADDRESS, text=body['text'], reply_to=body.get('reply_to'))
                if sender_name:
                    payload['from_name'] = sender_name
                if body.get('reply_to') and not chat._reply_previews(db, thread, {body['reply_to']}):
                    raise ValueError('Reply target is not in this conversation')
            records = []
            for key in keys:
                record = (dict(info=imported[key], owner=owner, scope=scope, created=time.time(), events=[])
                          if key in imported else dbs.require(db, KIND, key))
                if record['owner'] != owner or record['events'] or record['scope'] not in (None, scope):
                    raise ValueError('Attachment not available for this message')
                records.append(record)
            if records:
                if sum(r['info']['size'] for r in records) > service['config'].get('chat_message_bytes', 512 << 20):
                    raise ValueError('Message exceeds attachment byte limit')
                payload['attachments'] = [
                    ({**r['info'], 'transcription': transcriptions[r['info']['id']]}
                     if r['info']['id'] in transcriptions else r['info'])
                    for r in records
                ]
            event = publish_tx(db, 'agent.messages' if inbound else chat.STREAM, 'message.sent', payload,
                               sender, operation, body.get('reply_to'))
            dbs.put(db, 'chat_request', event['id'], {'shape': shape})
            for record in records:
                dbs.put(db, KIND, record['info']['id'], dict(record, scope=scope, thread=thread, events=[event['id']]))
            if inbound and records and scope:
                from . import attachment_routing
                staged = []
                for record in records:
                    info = record['info']
                    mime = str(info.get('mime') or '').lower()
                    kind = ('photo' if mime.startswith('image/') else
                            'audio' if mime.startswith('audio/') else
                            'video' if mime.startswith('video/') else 'document')
                    staged.append({
                        'kind': kind,
                        'path': str(root / 'chat-attachments' / info['id']),
                        'filename': info.get('name') or 'attachment.bin',
                        'sha256': info.get('sha256'),
                        'file_unique_id': info['id'],
                    })
                attachment_routing.route_staged(
                    db, scope, {'text': payload.get('text') or ''}, staged, event_id=event['id'],
                )
        snapshots.clear()
        return event
    except OSError as exc:
        raise ValueError('Cannot import attachment: ' + exc.strerror) from exc
    finally:
        for snap in snapshots:
            snap.discard()


def read_attachment(service, binding, actor, identity, sender, body):
    root = service['root']
    with contextlib.closing(dbs.reader(root)) as db:
        record = dbs.require(db, KIND, body['id'])
        thread = record.get('legacy', {}).get(body['event_id'], record.get('thread'))
        if body['event_id'] not in record['events'] or thread != origin(db, sender):
            raise ValueError('Attachment is not in this conversation')
        row = db.execute('SELECT * FROM events WHERE id=?', (body['event_id'],)).fetchone()
        execution = sender if actor['ephemeral'] else None
        if not row or not chat._thread_rows(db, sender, 'e.id=?', (body['event_id'],)) or not disclosure.readable(
                db, dbs.event(row), disclosure.execution_location(db, identity, execution),
                disclosure.execution_provider(db, identity, execution)):
            raise ValueError('Attachment unavailable')
    info = record['info']
    try:
        with (Path(root) / 'chat-attachments' / info['id']).open('rb') as src:
            with chat_files.create_destination(service, binding, body['destination']) as out:
                shutil.copyfileobj(src, out, BLOCK)
    except OSError as exc:
        raise ValueError('Cannot save attachment: ' + exc.strerror) from exc
    return info


def reconcile(root):
    """Index old Android sidecars once, before accepting new URL lines."""
    folder = Path(root) / 'chat-attachments'
    if not folder.is_dir():
        return
    drain_unlinks(root)
    with contextlib.closing(dbs.reader(root)) as db:
        legacy = {p.stem: p for p in folder.glob('*.json') if KEY.fullmatch(p.stem)
                  and not dbs.get(db, KIND, p.stem)}
        bindings = {}
        if legacy:
            for row in db.execute("""SELECT id,publisher,json_extract(payload,'$.to') AS recipient,
                    json_extract(payload,'$.text') AS text FROM events WHERE type='message.sent'
                    AND stream IN ('agent.messages','user.messages',?) AND json_type(payload,'$.text')='text'
                    AND instr(payload,?)""",
                                  (chat.STREAM, chat.ATTACHMENTS)):
                thread = row['recipient'] if row['publisher'] in (chat.ADDRESS, 'dashboard') else row['publisher']
                if not isinstance(thread, str):
                    continue
                for key in markers(row['text'] or ''):
                    if key in legacy:
                        bindings.setdefault(key, {})[row['id']] = origin(db, thread)
        for path in folder.iterdir():
            if (KEY.fullmatch(path.stem) and path.suffix in ('', '.part')
                    and path.stat().st_mtime < time.time() - 3600 and path.stem not in legacy
                    and not dbs.get(db, KIND, path.stem)):
                path.unlink(missing_ok=True)
    for key, sidecar in legacy.items():
        path = folder / key
        try:
            name = json.loads(sidecar.read_text())['name']
            with path.open('rb') as src:
                header = src.read(12)
                src.seek(0)
                digest = hashlib.file_digest(src, 'sha256').hexdigest()
            stat = path.stat()
        except (OSError, KeyError, TypeError, ValueError):
            continue  # Preserve unreadable legacy material rather than deleting it.
        threads = bindings.get(key, {})
        info = dict(id=key, name=name, size=stat.st_size, mime=mime(header), sha256=digest,
                    url=chat.ATTACHMENTS + key)
        with dbs.transaction(root) as db:
            dbs.put(db, KIND, key, dict(info=info, owner=chat.ADDRESS, scope=None, created=stat.st_mtime,
                                       events=list(threads), legacy=threads, thread=next(iter(threads.values()), None)))
    collect(root)


def collect(root):
    """Expire unbound uploads or detached originals. Remove authority before unlinking."""
    folder = Path(root) / 'chat-attachments'
    if not folder.is_dir():
        return
    cutoff = time.time() - 86400
    with contextlib.closing(dbs.reader(root)) as db:
        keys = [key for key, in db.execute("""SELECT id FROM objects AS o WHERE kind=? AND
            (json_extract(body,'$.created') < ? OR json_array_length(body,'$.events') > 0)
            AND NOT EXISTS (SELECT 1 FROM json_each(o.body,'$.events') AS ref JOIN events e ON e.id=ref.value
                            WHERE json_type(e.payload,'$.text')='text')""", (KIND, cutoff))]
    if not keys:
        return
    with dbs.transaction(root) as db:
        for key in keys:
            record = dbs.get(db, KIND, key)
            if not record or any(db.execute("SELECT 1 FROM events WHERE id=? AND json_type(payload,'$.text')='text'",
                                            (event,)).fetchone() for event in record['events']):
                continue
            db.execute('DELETE FROM objects WHERE kind=? AND id=?', (KIND, key))
            if record.get('upload'):
                db.execute("DELETE FROM objects WHERE kind='chat_upload' AND id=?", (record['upload'],))
            dbs.put(db, 'chat_unlink', key, {})
    drain_unlinks(root)


def drain_unlinks(root):
    # A crash after committing detachment must not resurrect an old sidecar as a new upload.
    folder = Path(root) / 'chat-attachments'
    with contextlib.closing(dbs.reader(root)) as db:
        pending = [key for key, in db.execute("SELECT id FROM objects WHERE kind='chat_unlink'")]
    for key in pending:
        (folder / (key + '.json')).unlink(missing_ok=True)
        (folder / key).unlink(missing_ok=True)
    if pending:
        with dbs.transaction(root) as db:
            db.executemany("DELETE FROM objects WHERE kind='chat_unlink' AND id=?", ((key,) for key in pending))
