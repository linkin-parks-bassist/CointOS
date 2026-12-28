"""Tests for local-only Telegram voice/audio auto-transcription and context presentation."""
from __future__ import annotations

import io
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from cointos import context, telegram_voice


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class TelegramVoiceTranscriptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tg-voice-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def _fake_opener(self, audio_bytes=b'OggS-fake-audio'):
        calls = []

        def opener(url, timeout=30):
            calls.append(url)
            if '/getFile?' in url:
                return _FakeResponse(json.dumps({
                    'ok': True,
                    'result': {'file_path': 'voice/file_1.oga', 'file_size': len(audio_bytes)},
                }).encode())
            return _FakeResponse(audio_bytes)

        return opener, calls

    def test_default_voice_auto_transcribes_in_temp_and_cleans_up(self):
        opener, calls = self._fake_opener(b'fake-ogg-bytes')
        seen_paths = []

        def fake_asr(path: Path):
            seen_paths.append(path)
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes(), b'fake-ogg-bytes')
            return {'status': 'ok', 'text': 'Check the build and restart the service.', 'engine': 'parakeet-local'}

        msg = {
            'message_id': 901,
            'from': {'id': 42},
            'voice': {'file_id': 'voice-abc', 'file_unique_id': 'u1', 'duration': 8, 'mime_type': 'audio/ogg'},
        }
        vt = telegram_voice.transcribe_message_audio(msg, 'SECRET-TOKEN', opener=opener, transcribe_fn=fake_asr)
        self.assertIsNotNone(vt)
        self.assertEqual(vt['status'], 'ok')
        self.assertEqual(vt['text'], 'Check the build and restart the service.')
        self.assertEqual(vt['engine'], 'parakeet-local')
        self.assertEqual(vt['file_id'], 'voice-abc')
        self.assertNotIn('path', vt)
        # Temp audio file must be deleted immediately after transcription
        self.assertEqual(len(seen_paths), 1)
        self.assertFalse(seen_paths[0].exists())

        event = {
            'id': 'evt_v1', 'seq': 701, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000000,
            'payload': {'route': 'bound', 'message': msg, 'voice_transcription': vt},
        }
        rendered = context.brief(event, None)
        self.assertIn('(telegram message_id 901)', rendered)
        self.assertIn('[voice clip attached (8s, not downloaded): call read_event(id=701) for voice file_id, then telegram_download_file]', rendered)
        self.assertIn('\nTranscription: Check the build and restart the service.', rendered)
        self.assertNotIn('[attachment]', rendered)

    def test_reuses_staged_file_and_renders_local_path_with_transcript_underneath(self):
        staged_file = self.base / 'u2_voice.ogg'
        staged_file.write_bytes(b'staged-ogg')
        opener, calls = self._fake_opener()
        msg = {
            'message_id': 902,
            'from': {'id': 42},
            'caption': 'Save this memo',
            'voice': {'file_id': 'voice-staged', 'file_unique_id': 'u2', 'duration': 15},
        }
        vt = telegram_voice.transcribe_message_audio(
            msg,
            'SECRET-TOKEN',
            staged_attachments=[{'kind': 'voice', 'path': str(staged_file)}],
            opener=opener,
            transcribe_fn=lambda p: {'status': 'ok', 'text': 'Remember to buy coffee.', 'engine': 'parakeet-local'},
        )
        # Zero Telegram network calls because the staged file was reused
        self.assertEqual(calls, [])
        self.assertEqual(vt['path'], str(staged_file))

        event = {
            'id': 'evt_v2', 'seq': 702, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000001,
            'payload': {
                'route': 'bound',
                'message': msg,
                'staged_attachments': [{'kind': 'voice', 'path': str(staged_file)}],
                'voice_transcription': vt,
            },
        }
        rendered = context.brief(event, None)
        self.assertIn(f'[voice clip attached (15s): {staged_file}]', rendered)
        self.assertIn('\nTranscription: Remember to buy coffee.', rendered)
        self.assertIn('Save this memo', rendered)

    def test_opt_out_caption_skips_download_and_transcription(self):
        opener, calls = self._fake_opener()
        msg = {
            'message_id': 903,
            'from': {'id': 42},
            'caption': "Don't transcribe this, just save it",
            'audio': {'file_id': 'audio-1', 'duration': 42, 'file_name': 'sample.mp3'},
        }
        vt = telegram_voice.transcribe_message_audio(msg, 'SECRET-TOKEN', opener=opener)
        self.assertEqual(calls, [])
        self.assertEqual(vt['status'], 'skipped')
        self.assertEqual(vt['reason'], 'opt_out')

        event = {
            'id': 'evt_v3', 'seq': 703, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000002,
            'payload': {'route': 'bound', 'message': msg, 'voice_transcription': vt},
        }
        rendered = context.brief(event, None)
        self.assertIn('[audio clip attached (42s, not downloaded):', rendered)
        self.assertIn('\nTranscription skipped (opt-out)', rendered)

    def test_failure_is_non_blocking_and_redacts_bot_token(self):
        def failing_opener(url, timeout=30):
            raise RuntimeError(f'boom for {url}')

        msg = {
            'message_id': 904,
            'from': {'id': 42},
            'voice': {'file_id': 'voice-fail', 'duration': 5},
        }
        vt = telegram_voice.transcribe_message_audio(msg, 'SUPER-SECRET-BOT-TOKEN', opener=failing_opener)
        self.assertEqual(vt['status'], 'failed')
        self.assertNotIn('SUPER-SECRET-BOT-TOKEN', vt['error'])

        event = {
            'id': 'evt_v4', 'seq': 704, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000003,
            'payload': {'route': 'bound', 'message': msg, 'voice_transcription': vt},
        }
        rendered = context.brief(event, None)
        self.assertIn('\nTranscription unavailable (', rendered)

    def test_local_dictated_unix_socket_protocol(self):
        # Use /tmp for short Unix socket path (<108 bytes).
        with tempfile.TemporaryDirectory(dir='/tmp', prefix='asr-sock-') as td:
            sock_path = Path(td) / 'ctl.sock'
            audio_file = Path(td) / 'clip.ogg'
            audio_file.write_bytes(b'ogg')

            received = []

            def server():
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
                    srv.bind(str(sock_path))
                    srv.listen(1)
                    conn, _ = srv.accept()
                    with conn:
                        req = json.loads(conn.recv(4096).decode())
                        received.append(req)
                        conn.sendall(json.dumps({'ok': True, 'text': 'Hello from local Parakeet'}).encode())

            t = threading.Thread(target=server, daemon=True)
            t.start()
            # Wait briefly for bind
            for _ in range(50):
                if sock_path.exists():
                    break
                t.join(0.01)

            res = telegram_voice.transcribe_audio(audio_file, sock_path=sock_path, timeout=5.0)
            t.join(timeout=2.0)
            self.assertEqual(res, {'status': 'ok', 'text': 'Hello from local Parakeet', 'engine': 'parakeet-local'})
            self.assertEqual(received[0]['cmd'], 'file')
            self.assertEqual(received[0]['path'], str(audio_file.resolve()))


if __name__ == '__main__':
    unittest.main()
