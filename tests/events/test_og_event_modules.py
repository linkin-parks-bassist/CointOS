"""Fast unit tests for telegram_attachments, attachment_routing, report_dedup, checks, transcript_cli, and update-telegram-tools."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from agent_events import (
    attachment_routing,
    checks,
    report_dedup,
    storage,
    telegram_attachments,
    transcript_cli,
)


class _FakeResponse:
    def __init__(self, payload: bytes):
        self._buf = io.BytesIO(payload)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TelegramAttachmentsTests(unittest.TestCase):
    def test_extract_media_largest_photo_and_all_types(self):
        message = {
            'photo': [
                {'file_id': 'p_small', 'file_unique_id': 'u_small', 'width': 90, 'height': 90, 'file_size': 1200},
                {'file_id': 'p_large', 'file_unique_id': 'u_large', 'width': 1280, 'height': 720, 'file_size': 95000},
                {'file_id': 'p_mid', 'file_unique_id': 'u_mid', 'width': 320, 'height': 180, 'file_size': 8000},
            ],
            'animation': {
                'file_id': 'anim1',
                'file_unique_id': 'u_anim',
                'file_name': 'clip.mp4',
                'mime_type': 'video/mp4',
                'file_size': 4096,
            },
            # Telegram compatibility duplicate of animation should be deduplicated.
            'document': {
                'file_id': 'doc_dup',
                'file_unique_id': 'u_anim',
                'file_name': 'clip.mp4',
                'mime_type': 'video/mp4',
                'file_size': 4096,
            },
            'audio': {'file_id': 'aud1', 'file_unique_id': 'u_aud', 'file_name': 'track.mp3', 'mime_type': 'audio/mpeg', 'file_size': 5000},
            'voice': {'file_id': 'voc1', 'file_unique_id': 'u_voc', 'mime_type': 'audio/ogg', 'file_size': 1500},
            'video': {'file_id': 'vid1', 'file_unique_id': 'u_vid', 'file_name': 'movie.mp4', 'mime_type': 'video/mp4', 'file_size': 9000},
        }
        items = telegram_attachments.extract_media(message)
        by_kind = {item['kind']: item for item in items}
        self.assertEqual(set(by_kind), {'photo', 'animation', 'audio', 'voice', 'video'})
        self.assertEqual(by_kind['photo']['file_id'], 'p_large')
        self.assertEqual(by_kind['photo']['size'], 95000)
        self.assertEqual(by_kind['audio']['filename'], 'track.mp3')
        self.assertEqual(by_kind['voice']['mime_type'], 'audio/ogg')

    def test_stage_replay_safe_and_error_isolation(self):
        token = '123456:SECRET_TOKEN_VALUE'
        good_bytes = b'hello telegram pdf'
        good_sha = hashlib.sha256(good_bytes).hexdigest()
        calls: list[str] = []

        def fake_opener(url: str, timeout: float = 30):
            calls.append(url)
            if 'getFile?file_id=doc_ok' in url:
                return _FakeResponse(json.dumps({'ok': True, 'result': {'file_path': 'docs/report.pdf', 'file_size': len(good_bytes)}}).encode())
            if 'file/bot' in url and url.endswith('docs/report.pdf'):
                return _FakeResponse(good_bytes)
            if 'getFile?file_id=doc_missing' in url:
                return _FakeResponse(json.dumps({'ok': False, 'description': f'file missing for {token}'}).encode())
            raise OSError('unexpected url ' + url)

        message = {
            'document': {'file_id': 'doc_ok', 'file_unique_id': 'uniq1', 'file_name': '../../report.pdf', 'mime_type': 'application/pdf', 'file_size': len(good_bytes)},
            'video': {'file_id': 'doc_big', 'file_unique_id': 'uniq_big', 'file_name': 'huge.mp4', 'file_size': 50 * 1024 * 1024},
            'audio': {'file_id': 'doc_missing', 'file_unique_id': 'uniq_miss', 'file_name': 'gone.mp3', 'file_size': 100},
        }

        with tempfile.TemporaryDirectory() as tmp:
            res1 = telegram_attachments.stage_message_attachments(message, token, tmp, opener=fake_opener)
            self.assertEqual(len(res1['staged']), 1)
            self.assertEqual(len(res1['errors']), 2)
            staged = res1['staged'][0]
            self.assertEqual(Path(staged['path']).name, 'uniq1_report.pdf')
            self.assertEqual(staged['sha256'], good_sha)
            self.assertFalse(staged['reused'])
            # Token must never leak into error messages.
            for err in res1['errors']:
                self.assertNotIn(token, err['error'])

            # Replay: existing staged file must skip re-download.
            calls.clear()
            res2 = telegram_attachments.stage_message_attachments(
                {'document': message['document']}, token, tmp, opener=fake_opener
            )
            self.assertEqual(calls, [])
            self.assertEqual(len(res2['staged']), 1)
            self.assertTrue(res2['staged'][0]['reused'])
            self.assertEqual(res2['staged'][0]['sha256'], good_sha)


class AttachmentRoutingTests(unittest.TestCase):
    def test_rules_captionless_routing_collision_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / 'inbox'
            staged_file = root / 'u1_invoice.pdf'
            payload = b'invoice-content-42'
            staged_file.write_bytes(payload)
            sha = hashlib.sha256(payload).hexdigest()

            db = sqlite3.connect(':memory:')
            rule = attachment_routing.add_rule(
                db, rule_id='r1', identity='alice', destination=dest, kinds=['document'], match_captionless_only=True
            )
            self.assertTrue(rule['enabled'])
            self.assertEqual(len(attachment_routing.list_rules(db, identity='alice')), 1)

            staged = [{'kind': 'document', 'file_id': 'f1', 'file_unique_id': 'u1', 'filename': 'invoice.pdf', 'path': str(staged_file), 'sha256': sha}]

            # Captioned message is ignored when match_captionless_only=True.
            skipped = attachment_routing.route_staged(db, 'alice', {'caption': 'please read'}, staged, event_id='evt1')
            self.assertFalse(skipped['routed'])
            self.assertEqual(skipped['receipts'], [])

            # Captionless message routes atomically and verifies SHA256.
            first = attachment_routing.route_staged(db, 'alice', {}, staged, event_id='evt2')
            self.assertTrue(first['routed'])
            self.assertEqual(first['receipts'][0]['status'], 'delivered')
            dest1 = Path(first['receipts'][0]['destination_path'])
            self.assertEqual(dest1.name, 'invoice.pdf')
            self.assertEqual(dest1.read_bytes(), payload)

            # Second delivery avoids overwrite collision.
            second = attachment_routing.route_staged(db, 'alice', {}, staged, event_id='evt3')
            self.assertTrue(second['routed'])
            dest2 = Path(second['receipts'][0]['destination_path'])
            self.assertEqual(dest2.name, 'invoice_1.pdf')
            self.assertEqual(dest2.read_bytes(), payload)

            # Failed delivery (bad sha256 or missing source), then recovered via retry_failed.
            missing_src = root / 'u2_later.pdf'
            bad = attachment_routing.route_staged(
                db,
                'alice',
                {},
                [{'kind': 'document', 'file_id': 'f2', 'file_unique_id': 'u2', 'filename': 'later.pdf', 'path': str(missing_src), 'sha256': sha}],
                event_id='evt4',
            )
            self.assertFalse(bad['routed'])
            self.assertEqual(bad['receipts'][0]['status'], 'failed')

            # Retry before file exists skips it.
            retry0 = attachment_routing.retry_failed(db, identity='alice')
            self.assertEqual(retry0['retried'], 0)
            self.assertEqual(retry0['skipped'], 1)

            # Once file appears, retry_failed delivers it.
            missing_src.write_bytes(payload)
            retry1 = attachment_routing.retry_failed(db, identity='alice')
            self.assertEqual(retry1['delivered'], 1)
            self.assertEqual(retry1['failed'], 0)
            self.assertTrue(Path(retry1['receipts'][0]['destination_path']).is_file())

            # stop_rule disables further routing.
            stopped = attachment_routing.stop_rule(db, 'r1', identity='alice')
            self.assertFalse(stopped['enabled'])
            after_stop = attachment_routing.route_staged(db, 'alice', {}, staged, event_id='evt5')
            self.assertFalse(after_stop['routed'])

            st = attachment_routing.status(db, identity='alice')
            self.assertEqual(len(st['rules']), 1)
            self.assertEqual(len(st['receipts']), 3)
            db.close()


class ReportDedupTests(unittest.TestCase):
    def test_record_or_check_and_list(self):
        db = sqlite3.connect(':memory:')
        first = report_dedup.record_or_check(
            db, identity='alice', location='tg:100', milestone='build-42', summary='green'
        )
        self.assertFalse(first['duplicate'])
        self.assertEqual(first['record']['summary'], 'green')

        second = report_dedup.record_or_check(
            db, identity='alice', location='tg:100', milestone='build-42', summary='green again'
        )
        self.assertTrue(second['duplicate'])
        self.assertEqual(second['previous']['key'], first['record']['key'])
        self.assertEqual(second['previous']['summary'], 'green')

        report_dedup.record_or_check(db, identity='bob', location='tg:100', milestone='build-42', summary='bob ok')
        self.assertEqual(len(report_dedup.list_reported(db)), 2)
        self.assertEqual(len(report_dedup.list_reported(db, identity='alice')), 1)
        db.close()


class ChecksTests(unittest.TestCase):
    def test_detects_stalled_deliveries_runtime_stalls_and_orphaned_identities(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(tmp)
            now = 2000.0
            with storage.transaction(root) as db:
                storage.put(db, 'identities', 'active_ok', {'id': 'active_ok', 'state': 'active', 'instance': 'inst_1'})
                storage.put(db, 'identities', 'orphan_1', {'id': 'orphan_1', 'state': 'active', 'instance': 'inst_missing'})
                storage.put(db, 'identities', 'stopped_1', {'id': 'stopped_1', 'state': 'stopped', 'instance': 'inst_gone'})
                db.execute(
                    'INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)',
                    ('evt_old', 's', 't', '{}', 'p', now - 900, None, 'op1', 'fp1'),
                )
                db.execute(
                    'INSERT INTO deliveries(id,event,target,subscription,status,request,error) VALUES(?,?,?,?,?,?,?)',
                    ('del_old', 'evt_old', 'active_ok', 'sub1', 'pending', None, 'timeout'),
                )
                db.execute(
                    'INSERT INTO deliveries(id,event,target,subscription,status,request,error) VALUES(?,?,?,?,?,?,?)',
                    ('del_err2', 'evt_old', 'active_ok', 'sub1', 'failed', None, 'timeout'),
                )

            runtime_instances = [
                {
                    'id': 'inst_1',
                    'state': 'running',
                    'last_activity': now - 700,
                    'requests': [{'id': 'req_1', 'state': 'running', 'updated_at': now - 750}],
                }
            ]
            result = checks.run_checks(root, now=now, stall_seconds=600, runtime_instances=runtime_instances)
            self.assertFalse(result['ok'])
            self.assertEqual(result['checked_at'], now)
            codes = {f['code'] for f in result['findings']}
            self.assertIn('delivery_stalled', codes)
            self.assertIn('delivery_repeated_errors', codes)
            self.assertIn('runtime_instance_stalled', codes)
            self.assertIn('runtime_request_stalled', codes)
            self.assertIn('orphaned_identity', codes)
            subjects = {f['subject'] for f in result['findings']}
            self.assertIn('orphan_1', subjects)
            self.assertNotIn('stopped_1', subjects)

    def test_healthy_tick_returns_ok_true(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(tmp)
            now = 2000.0
            with storage.transaction(root) as db:
                storage.put(db, 'identities', 'alice', {'id': 'alice', 'state': 'active', 'instance': 'inst_1'})
            result = checks.run_checks(
                root,
                now=now,
                stall_seconds=600,
                runtime_instances=[{'id': 'inst_1', 'state': 'running', 'last_activity': now - 10, 'requests': []}],
                deliveries=[{'id': 'd1', 'status': 'pending', 'at': now - 5, 'error': None}],
            )
            self.assertTrue(result['ok'])
            self.assertEqual(result['findings'], [])


class TranscriptCliTests(unittest.TestCase):
    def setUp(self):
        self.messages = [
            {
                'id': 'm0',
                'type': 'user',
                'time': {'created': 1700000000000},
                'parts': [{'type': 'text', 'text': 'Check disk usage please.'}],
            },
            {
                'id': 'm1',
                'type': 'assistant',
                'time': {'created': 1700000005000},
                'parts': [
                    {'type': 'text', 'text': 'Running df now.'},
                    {
                        'type': 'tool',
                        'tool': 'bash',
                        'state': {'status': 'completed', 'input': {'command': 'df -h'}, 'output': '10G free'},
                    },
                ],
            },
        ]

    def test_format_transcript_modes(self):
        txt = transcript_cli.format_transcript(self.messages, fmt='text')
        self.assertIn('[0] USER', txt)
        self.assertIn('[tool: bash (completed)]', txt)
        self.assertIn('10G free', txt)

        md = transcript_cli.format_transcript(self.messages, fmt='markdown')
        self.assertIn('## [0] User', md)
        self.assertIn('**Tool `bash`** (completed)', md)

        raw_json = transcript_cli.format_transcript({'messages': self.messages}, fmt='json')
        parsed = json.loads(raw_json)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[1]['parts'][1]['name'], 'bash')

        with self.assertRaises(ValueError):
            transcript_cli.format_transcript(self.messages, fmt='xml')

    def test_format_turn_log_summary_and_single_index(self):
        summary = transcript_cli.format_turn_log(self.messages, limit=1)
        self.assertNotIn('[0] user:', summary)
        self.assertIn('[1] assistant:', summary)
        self.assertIn('tools: bash', summary)

        detail = transcript_cli.format_turn_log(self.messages, index=1)
        self.assertIn('Turn [1] ASSISTANT', detail)
        self.assertIn('df -h', detail)

        with self.assertRaises(IndexError):
            transcript_cli.format_turn_log(self.messages, index=5)


class UpdateTelegramToolsScriptTests(unittest.TestCase):
    def test_script_parses_local_html_and_excludes_service_methods(self):
        sample_html = """
        <html><body>
          <h4><a class="anchor" name="getupdates"></a>getUpdates</h4>
          <table><tr><th>Parameter</th><th>Type</th><th>Required</th><th>Description</th></tr>
            <tr><td>offset</td><td>Integer</td><td>Optional</td><td>Offset</td></tr>
          </table>
          <h4><a class="anchor" name="sendmessage"></a>sendMessage</h4>
          <table><tr><th>Parameter</th><th>Type</th><th>Required</th><th>Description</th></tr>
            <tr><td>chat_id</td><td>Integer or String</td><td>Yes</td><td>Chat</td></tr>
            <tr><td>text</td><td>String</td><td>Yes</td><td>Text</td></tr>
          </table>
          <h4><a class="anchor" name="message"></a>Message</h4>
          <table><tr><th>Field</th><th>Type</th><th>Description</th></tr>
            <tr><td>message_id</td><td>Integer</td><td>Unique message identifier</td></tr>
            <tr><td>caption</td><td>String</td><td>Optional. Caption for media</td></tr>
          </table>
        </body></html>
        """
        script = Path(__file__).resolve().parents[2] / 'scripts' / 'update-telegram-tools'
        with tempfile.TemporaryDirectory() as tmp:
            html_in = Path(tmp) / 'api.html'
            json_out = Path(tmp) / 'methods.json'
            html_in.write_text(sample_html, encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(script), '--input', str(html_in), '--output', str(json_out)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn('1 methods and 1 types', proc.stdout)
            catalog = json.loads(json_out.read_text(encoding='utf-8'))
            self.assertNotIn('getUpdates', catalog['methods'])
            self.assertIn('sendMessage', catalog['methods'])
            self.assertTrue(catalog['methods']['sendMessage']['text']['required'])
            self.assertTrue(catalog['types']['Message']['message_id']['required'])
            self.assertFalse(catalog['types']['Message']['caption']['required'])


if __name__ == '__main__':
    unittest.main()
