"""Tests for backend-agnostic local Parakeet ASR (cointos.local_asr)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from cointos import hub_speech, local_asr, telegram_voice


def _start_unix_asr_server(sock_path: Path, handler):
    """Run a single- or multi-request AF_UNIX server in a background thread."""
    ready = threading.Event()

    def serve():
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
            srv.bind(str(sock_path))
            srv.listen(4)
            ready.set()
            handler(srv)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    ready.wait(timeout=2.0)
    return thread


class LocalAsrTests(unittest.TestCase):
    def test_zero_telegram_references_and_standalone_import(self):
        source = Path(local_asr.__file__).read_text(encoding='utf-8')
        self.assertNotIn('telegram', source.lower())

        # Fresh interpreter import must not pull in any Telegram module.
        repo_root = Path(local_asr.__file__).resolve().parents[1]
        proc = subprocess.run(
            [
                sys.executable,
                '-c',
                (
                    'import sys, cointos.local_asr as m; '
                    'tg = [k for k in sys.modules if "telegram" in k.lower()]; '
                    'assert not tg, f"unexpected telegram imports: {tg}"; '
                    'assert callable(m.transcribe_audio) and callable(m.default_socket_path); '
                    'assert m.DEFAULT_TIMEOUT == 30.0'
                ),
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_reexports_and_hub_wiring(self):
        self.assertIs(hub_speech.transcribe_audio, local_asr.transcribe_audio)
        self.assertIs(telegram_voice.transcribe_audio, local_asr.transcribe_audio)
        self.assertIs(telegram_voice.default_socket_path, local_asr.default_socket_path)
        self.assertEqual(telegram_voice.DEFAULT_TIMEOUT, local_asr.DEFAULT_TIMEOUT)

    def test_default_socket_path_respects_xdg_runtime_dir_and_fallback(self):
        with patch.dict(os.environ, {'XDG_RUNTIME_DIR': '/tmp/custom-xdg'}, clear=False):
            self.assertEqual(local_asr.default_socket_path(), Path('/tmp/custom-xdg/dictate/ctl.sock'))

        env = {k: v for k, v in os.environ.items() if k != 'XDG_RUNTIME_DIR'}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                local_asr.default_socket_path(),
                Path(f'/run/user/{os.getuid()}/dictate/ctl.sock'),
            )

    def test_missing_file_and_missing_socket_errors(self):
        with tempfile.TemporaryDirectory(prefix='local-asr-') as td:
            base = Path(td)
            missing_audio = base / 'nope.wav'
            fake_sock = base / 'ctl.sock'
            self.assertEqual(
                local_asr.transcribe_audio(missing_audio, sock_path=fake_sock),
                {'status': 'failed', 'error': 'audio file not found'},
            )
            audio = base / 'clip.wav'
            audio.write_bytes(b'RIFF')
            self.assertEqual(
                local_asr.transcribe_audio(audio, sock_path=fake_sock),
                {'status': 'failed', 'error': 'local transcription daemon unavailable'},
            )

    def test_unix_socket_protocol_success(self):
        with tempfile.TemporaryDirectory(dir='/tmp', prefix='local-asr-sock-') as td:
            sock_path = Path(td) / 'ctl.sock'
            audio_file = Path(td) / 'clip.wav'
            audio_file.write_bytes(b'fake-wav')
            received = []

            def handle(srv):
                conn, _ = srv.accept()
                with conn:
                    req = json.loads(conn.recv(4096).decode('utf-8'))
                    received.append(req)
                    conn.sendall(json.dumps({'ok': True, 'text': '  Parakeet local ok  '}).encode('utf-8'))

            t = _start_unix_asr_server(sock_path, handle)
            res = local_asr.transcribe_audio(audio_file, sock_path=sock_path, timeout=5.0)
            t.join(timeout=2.0)

            self.assertEqual(res, {'status': 'ok', 'text': 'Parakeet local ok', 'engine': 'parakeet-local'})
            self.assertEqual(received, [{'cmd': 'file', 'path': str(audio_file.resolve())}])

    def test_ffmpeg_wav_fallback_on_direct_decode_failure(self):
        with tempfile.TemporaryDirectory(dir='/tmp', prefix='local-asr-fb-') as td:
            sock_path = Path(td) / 'ctl.sock'
            audio_file = Path(td) / 'clip.m4a'
            audio_file.write_bytes(b'fake-m4a')
            seen_paths = []

            def handle(srv):
                for idx in range(2):
                    conn, _ = srv.accept()
                    with conn:
                        req = json.loads(conn.recv(4096).decode('utf-8'))
                        seen_paths.append(Path(req['path']))
                        if idx == 0:
                            conn.sendall(json.dumps({'ok': False, 'error': 'unsupported container'}).encode('utf-8'))
                        else:
                            conn.sendall(json.dumps({'ok': True, 'text': 'Converted via ffmpeg'}).encode('utf-8'))

            def fake_convert(src: Path, dst: Path, timeout: float) -> None:
                self.assertEqual(src, audio_file)
                dst.write_bytes(b'RIFF-converted')

            t = _start_unix_asr_server(sock_path, handle)
            with patch.object(local_asr, '_convert_to_wav', side_effect=fake_convert) as conv:
                res = local_asr.transcribe_audio(audio_file, sock_path=sock_path, timeout=5.0)
            t.join(timeout=2.0)

            self.assertEqual(res, {'status': 'ok', 'text': 'Converted via ffmpeg', 'engine': 'parakeet-local'})
            conv.assert_called_once()
            self.assertEqual(len(seen_paths), 2)
            self.assertEqual(seen_paths[0], audio_file.resolve())
            self.assertEqual(seen_paths[1].name, 'audio.wav')
            self.assertFalse(seen_paths[1].exists())

    def test_fallback_failure_preserves_original_error(self):
        with tempfile.TemporaryDirectory(dir='/tmp', prefix='local-asr-err-') as td:
            sock_path = Path(td) / 'ctl.sock'
            audio_file = Path(td) / 'clip.ogg'
            audio_file.write_bytes(b'bad')

            def handle(srv):
                conn, _ = srv.accept()
                with conn:
                    conn.recv(4096)
                    conn.sendall(json.dumps({'ok': False, 'error': 'primary daemon error'}).encode('utf-8'))

            t = _start_unix_asr_server(sock_path, handle)
            with patch.object(local_asr, '_convert_to_wav', side_effect=RuntimeError('ffmpeg missing')):
                res = local_asr.transcribe_audio(audio_file, sock_path=sock_path, timeout=5.0)
            t.join(timeout=2.0)

            self.assertEqual(res, {'status': 'failed', 'error': 'primary daemon error'})


if __name__ == '__main__':
    unittest.main()
