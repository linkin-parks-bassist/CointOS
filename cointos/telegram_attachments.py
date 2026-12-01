"""Replay-safe extraction and staging of Telegram message attachments."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_TIMEOUT = 30
_CHUNK_SIZE = 65536

_DEFAULT_NAMES = {
    'photo': ('photo.jpg', 'image/jpeg'),
    'voice': ('voice.ogg', 'audio/ogg'),
    'audio': ('audio.mp3', 'audio/mpeg'),
    'video': ('video.mp4', 'video/mp4'),
    'animation': ('animation.mp4', 'video/mp4'),
    'document': ('document.bin', 'application/octet-stream'),
}


def _safe_segment(value: str, fallback: str) -> str:
    name = os.path.basename((value or '').replace('\\', '/')).strip()
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', name).lstrip('._')
    return name[:180] or fallback


def _default_filename(kind: str, mime_type: str | None) -> str:
    fallback_name, _ = _DEFAULT_NAMES.get(kind, ('attachment.bin', 'application/octet-stream'))
    if mime_type:
        ext = mimetypes.guess_extension(mime_type.split(';', 1)[0].strip())
        if ext:
            return f'{kind}{ext}'
    return fallback_name


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open('rb') as handle:
        while chunk := handle.read(_CHUNK_SIZE):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _redact(text: str, token: str) -> str:
    return text.replace(token, '[redacted]') if token else text


def _open_url(opener, url: str, timeout: float):
    if opener is None:
        return urllib.request.urlopen(url, timeout=timeout)
    if hasattr(opener, 'open'):
        return opener.open(url, timeout=timeout)
    return opener(url, timeout=timeout)


def extract_media(message: dict | None) -> list[dict]:
    """Extract normalized attachment descriptors from a Telegram message dict."""
    if not isinstance(message, dict):
        return []

    items: list[dict] = []
    seen_unique: set[str] = set()

    photos = message.get('photo')
    if isinstance(photos, list):
        candidates = [p for p in photos if isinstance(p, dict) and p.get('file_id')]
        if candidates:
            largest = max(
                candidates,
                key=lambda p: (
                    p.get('file_size') or 0,
                    (p.get('width') or 0) * (p.get('height') or 0),
                ),
            )
            unique = str(largest.get('file_unique_id') or '')
            if unique:
                seen_unique.add(unique)
            items.append({
                'kind': 'photo',
                'file_id': str(largest['file_id']),
                'file_unique_id': unique,
                'filename': _default_filename('photo', 'image/jpeg'),
                'mime_type': 'image/jpeg',
                'size': largest.get('file_size'),
            })

    # Inspect animation before document so Telegram's compatibility duplicate is skipped.
    for kind in ('animation', 'document', 'audio', 'voice', 'video'):
        media = message.get(kind)
        if not isinstance(media, dict) or not media.get('file_id'):
            continue
        unique = str(media.get('file_unique_id') or '')
        if unique and unique in seen_unique:
            continue
        if unique:
            seen_unique.add(unique)
        _, default_mime = _DEFAULT_NAMES[kind]
        mime_type = media.get('mime_type') or (default_mime if kind == 'voice' else None)
        filename = media.get('file_name') or _default_filename(kind, mime_type)
        items.append({
            'kind': kind,
            'file_id': str(media['file_id']),
            'file_unique_id': unique,
            'filename': str(filename),
            'mime_type': mime_type,
            'size': media.get('file_size'),
        })

    return items


def stage_message_attachments(
    message: dict | None,
    bot_token: str,
    staging_root: str | os.PathLike,
    *,
    opener=None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """Download message attachments into staging_root without re-downloading existing files."""
    root = Path(staging_root).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    staged: list[dict] = []
    errors: list[dict] = []

    for descriptor in extract_media(message):
        kind = descriptor['kind']
        file_id = descriptor['file_id']
        unique_id = descriptor['file_unique_id'] or file_id
        safe_id = _safe_segment(unique_id, 'file')
        safe_name = _safe_segment(descriptor.get('filename') or '', _default_filename(kind, descriptor.get('mime_type')))
        target = root / f'{safe_id}_{safe_name}'

        if target.is_file():
            try:
                sha256, size = _sha256_file(target)
                staged.append({
                    **descriptor,
                    'path': str(target),
                    'sha256': sha256,
                    'size': size,
                    'reused': True,
                })
                continue
            except OSError as exc:
                errors.append({**descriptor, 'error': _redact(str(exc), bot_token)})
                continue

        declared_size = descriptor.get('size')
        if isinstance(declared_size, int) and declared_size > max_bytes:
            errors.append({**descriptor, 'error': f'file exceeds limit ({declared_size} > {max_bytes} bytes)'})
            continue

        temp_path: Path | None = None
        try:
            get_file_url = (
                f'https://api.telegram.org/bot{bot_token}/getFile'
                f'?file_id={urllib.parse.quote(file_id, safe="")}'
            )
            with _open_url(opener, get_file_url, timeout) as resp:
                payload = json.loads(resp.read().decode('utf-8'))
            if not isinstance(payload, dict) or not payload.get('ok'):
                desc = payload.get('description', 'getFile failed') if isinstance(payload, dict) else 'invalid getFile response'
                raise ValueError(str(desc))
            result = payload.get('result') or {}
            file_path = result.get('file_path')
            if not file_path:
                raise ValueError('getFile response missing file_path')
            remote_size = result.get('file_size')
            if isinstance(remote_size, int) and remote_size > max_bytes:
                raise ValueError(f'file exceeds limit ({remote_size} > {max_bytes} bytes)')

            download_url = f'https://api.telegram.org/file/bot{bot_token}/{file_path.lstrip("/")}'
            fd, raw_tmp = tempfile.mkstemp(prefix='.stage_', dir=root)
            temp_path = Path(raw_tmp)
            digest = hashlib.sha256()
            total = 0
            try:
                with os.fdopen(fd, 'wb') as out, _open_url(opener, download_url, timeout) as resp:
                    while chunk := resp.read(_CHUNK_SIZE):
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError(f'downloaded file exceeds limit ({max_bytes} bytes)')
                        digest.update(chunk)
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temp_path, target)
                temp_path = None
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)

            staged.append({
                **descriptor,
                'path': str(target),
                'sha256': digest.hexdigest(),
                'size': total,
                'reused': False,
            })
        except Exception as exc:
            errors.append({**descriptor, 'error': _redact(str(exc), bot_token)})

    return {'staged': staged, 'errors': errors}
