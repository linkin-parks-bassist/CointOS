"""Backend-agnostic, local-only on-host audio transcription via Parakeet.

Audio never leaves the host: transcription uses the local Parakeet-TDT daemon
over its Unix domain socket (``$XDG_RUNTIME_DIR/dictate/ctl.sock``).  Formats
that soundfile cannot decode directly (such as m4a, mp3, or aac) fall back to
converting to 16 kHz mono PCM16 WAV via ``ffmpeg`` in a private ``0700``
temporary directory.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile

DEFAULT_TIMEOUT = 30.0


def default_socket_path() -> Path:
    runtime_dir = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
    return Path(runtime_dir) / 'dictate' / 'ctl.sock'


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
