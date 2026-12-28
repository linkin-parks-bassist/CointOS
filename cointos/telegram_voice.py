"""Local-only, event-driven auto-transcription for incoming Telegram voice and audio clips.

Audio never leaves the host: transcription uses the local Parakeet-TDT daemon
over its Unix domain socket (``$XDG_RUNTIME_DIR/dictate/ctl.sock``).  When a
message has no persistent ``staging_root``, audio is downloaded to a private
``0600`` temporary directory, transcribed locally, and immediately unlinked so
instruction clips leave zero disk clutter while still exposing ``file_id`` for
on-demand retrieval via ``telegram_download_file``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import urllib.parse
import urllib.request

from . import telegram_attachments

DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_BYTES = telegram_attachments.DEFAULT_MAX_BYTES

_OPT_OUT_RE = re.compile(
    r'\b(?:no\s+transcri(?:be|ption|pt)|do\s+not\s+transcribe|don\'?t\s+transcribe|skip\s+transcri(?:be|ption|pt))\b|#notranscribe\b',
    re.IGNORECASE,
)


def default_socket_path() -> Path:
    runtime_dir = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
    return Path(runtime_dir) / 'dictate' / 'ctl.sock'


def extract_audio_descriptor(message: dict) -> dict | None:
    """Return descriptor for the first voice or audio attachment in a Telegram message."""
    if not isinstance(message, dict):
        return None
    for kind in ('voice', 'audio'):
        media = message.get(kind)
        if isinstance(media, dict) and media.get('file_id'):
            mime = media.get('mime_type') or ('audio/ogg' if kind == 'voice' else 'audio/mpeg')
            default_name = 'voice.ogg' if kind == 'voice' else 'audio.mp3'
            return {
                'kind': kind,
                'file_id': str(media['file_id']),
                'file_unique_id': str(media.get('file_unique_id') or ''),
                'duration': media.get('duration') if isinstance(media.get('duration'), (int, float)) else None,
                'mime_type': mime,
                'filename': str(media.get('file_name') or default_name),
                'size': media.get('file_size'),
            }
    return None


def has_voice_or_audio(message: dict) -> bool:
    return extract_audio_descriptor(message) is not None


def is_opted_out(message: dict) -> bool:
    if not isinstance(message, dict):
        return False
    caption = message.get('caption') or message.get('text') or ''
    return isinstance(caption, str) and bool(_OPT_OUT_RE.search(caption))


def _query_dictated(audio_path: Path, sock_path: Path, timeout: float) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(sock_path))
        payload = json.dumps({'cmd': 'file', 'path': str(audio_path.resolve())}) + '\n'
        sock.sendall(payload.encode('utf-8'))
        sock.shutdown(socket.SHUT_WR)
        chunks = []
        while True:
            part = sock.recv(4096)
            if not part:
                break
            chunks.append(part)
    raw = b''.join(chunks).decode('utf-8', errors='replace').strip()
    if not raw:
        raise RuntimeError('local transcription daemon returned empty response')
    resp = json.loads(raw)
    if not isinstance(resp, dict) or not resp.get('ok'):
        raise RuntimeError(str((resp or {}).get('error') or 'local transcription daemon refused request'))
    return resp


def _convert_to_wav(src: Path, dst: Path, timeout: float) -> None:
    proc = subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-y', '-i', str(src), '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', str(dst)],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or 'ffmpeg conversion failed').strip())


def transcribe_audio(
    audio_path: str | Path,
    *,
    sock_path: str | Path | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """Transcribe a local audio file strictly on-host via the local Parakeet daemon."""
    path = Path(audio_path)
    sock = Path(sock_path) if sock_path is not None else default_socket_path()
    if not path.is_file():
        return {'status': 'failed', 'error': 'audio file not found'}
    if not sock.exists():
        return {'status': 'failed', 'error': 'local transcription daemon unavailable'}
    try:
        try:
            resp = _query_dictated(path, sock, timeout)
        except Exception as first_err:
            # Formats soundfile cannot decode directly (e.g. m4a/mp3/aac) are converted via ffmpeg.
            with tempfile.TemporaryDirectory(prefix='cointos-asr-wav-') as td:
                os.chmod(td, 0o700)
                wav_path = Path(td) / 'audio.wav'
                try:
                    _convert_to_wav(path, wav_path, timeout)
                    resp = _query_dictated(wav_path, sock, timeout)
                except Exception:
                    raise first_err
        text = str(resp.get('text') or '').strip()
        return {'status': 'ok', 'text': text, 'engine': 'parakeet-local'}
    except Exception as exc:
        return {'status': 'failed', 'error': str(exc)}


def _download_telegram_file(
    file_id: str,
    bot_token: str,
    dest_path: Path,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    opener=None,
) -> int:
    meta_url = f'https://api.telegram.org/bot{bot_token}/getFile?file_id={urllib.parse.quote(file_id, safe="")}'
    with telegram_attachments._open_url(opener, meta_url, timeout) as resp:
        meta = json.load(resp)
    if not isinstance(meta, dict) or not meta.get('ok'):
        raise RuntimeError('Telegram getFile failed')
    file_path = (meta.get('result') or {}).get('file_path')
    if not isinstance(file_path, str) or not file_path:
        raise RuntimeError('Telegram getFile omitted file_path')
    file_size = (meta.get('result') or {}).get('file_size')
    if isinstance(file_size, int) and file_size > max_bytes:
        raise ValueError(f'audio file exceeds limit ({max_bytes} bytes)')
    download_url = f'https://api.telegram.org/file/bot{bot_token}/{urllib.parse.quote(file_path.lstrip("/"), safe="/")}'
    total = 0
    fd = os.open(str(dest_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as out, telegram_attachments._open_url(opener, download_url, timeout) as resp:
        while chunk := resp.read(telegram_attachments._CHUNK_SIZE):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f'audio file exceeds limit ({max_bytes} bytes)')
            out.write(chunk)
        out.flush()
    return total


def transcribe_message_audio(
    message: dict,
    bot_token: str,
    *,
    staged_attachments: list[dict] | None = None,
    staging_root: str | Path | None = None,
    sock_path: str | Path | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    opener=None,
    transcribe_fn=None,
) -> dict | None:
    """Download (if needed) and locally transcribe a Telegram voice or audio message."""
    desc = extract_audio_descriptor(message)
    if desc is None:
        return None
    base = {
        'kind': desc['kind'],
        'file_id': desc['file_id'],
        'duration': desc['duration'],
    }
    if is_opted_out(message):
        return {**base, 'status': 'skipped', 'reason': 'opt_out'}

    asr = transcribe_fn or (lambda p: transcribe_audio(p, sock_path=sock_path, timeout=timeout))

    # 1. Reuse already-staged local file if present.
    if isinstance(staged_attachments, list):
        for item in staged_attachments:
            if (isinstance(item, dict) and item.get('kind') == desc['kind']
                    and isinstance(item.get('path'), str) and Path(item['path']).is_file()):
                res = asr(Path(item['path']))
                return {**base, 'path': item['path'], **res}

    # 2. If staging_root is configured, stage durably so both attachment path and transcript are available.
    if staging_root is not None:
        try:
            staged = telegram_attachments.stage_message_attachments(
                {desc['kind']: message[desc['kind']], 'message_id': message.get('message_id'), 'chat': message.get('chat')},
                bot_token,
                staging_root,
                max_bytes=max_bytes,
                timeout=timeout,
                opener=opener,
            )
            if staged['staged']:
                item = staged['staged'][0]
                res = asr(Path(item['path']))
                return {**base, 'path': item['path'], '_staged_item': item, **res}
            err = staged['errors'][0]['error'] if staged['errors'] else 'audio download failed'
            return {**base, 'status': 'failed', 'error': telegram_attachments._redact(str(err), bot_token)}
        except Exception as exc:
            return {**base, 'status': 'failed', 'error': telegram_attachments._redact(str(exc), bot_token)}

    # 3. No staging_root: download to private 0600 temp dir, transcribe locally, unlink immediately.
    try:
        with tempfile.TemporaryDirectory(prefix='cointos-voice-') as td:
            os.chmod(td, 0o700)
            suffix = Path(desc['filename']).suffix or ('.ogg' if desc['kind'] == 'voice' else '.mp3')
            temp_audio = Path(td) / ('clip' + suffix)
            _download_telegram_file(
                desc['file_id'], bot_token, temp_audio,
                timeout=timeout, max_bytes=max_bytes, opener=opener,
            )
            res = asr(temp_audio)
            return {**base, **res}
    except Exception as exc:
        return {**base, 'status': 'failed', 'error': telegram_attachments._redact(str(exc), bot_token)}
