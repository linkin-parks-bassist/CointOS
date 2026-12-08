"""Tests for the user-session allowlisted service restart helper."""
import json
from pathlib import Path
import tempfile
import unittest
from cointos import service_restart_helper as helper


class ServiceRestartHelperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.watch_dir = self.root / 'watch'
        self.req_dir = self.watch_dir / 'requests'
        self.res_dir = self.watch_dir / 'results'
        self.req_dir.mkdir(parents=True)
        self.audit_log = self.root / 'audit.jsonl'
        self.config_path = self.root / 'helper.json'
        self.config_path.write_text(json.dumps({
            'watch_dirs': [str(self.watch_dir)],
            'audit_log': str(self.audit_log),
            'poll_seconds': 0.1,
            'allowlist': {
                'example-bridge.service': ['tools-maintainer', 'coordinator'],
            },
        }), encoding='utf-8')
        self.config = helper.load_config(self.config_path)

    def _audit_entries(self):
        return [json.loads(line) for line in self.audit_log.read_text(encoding='utf-8').splitlines() if line.strip()]

    def test_allowlisted_unit_restarts_and_writes_audit_and_result(self):
        called = []

        def fake_runner(unit):
            called.append(unit)
            return {
                'ok': True, 'returncode': 0, 'pid': 424242,
                'active_state': 'active', 'sub_state': 'running',
                'started_at': 'Wed 2026-12-09 11:00:00 AEDT', 'result': 'success',
            }

        req_file = self.req_dir / 'req-001.json'
        req_file.write_text(json.dumps({
            'id': 'req-001',
            'unit': 'example-bridge.service',
            'requester': 'tools-maintainer',
            'reason': 'deploy updated bridge',
        }), encoding='utf-8')

        processed = helper.poll_once(self.config, runner=fake_runner)
        self.assertEqual(len(processed), 1)
        self.assertEqual(called, ['example-bridge.service'])
        self.assertFalse(req_file.exists())

        result = json.loads((self.res_dir / 'req-001.json').read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['decision'], 'restarted')
        self.assertEqual(result['pid'], 424242)
        self.assertEqual(result['requester'], 'tools-maintainer')

        audit = self._audit_entries()
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]['decision'], 'restarted')
        self.assertEqual(audit[0]['unit'], 'example-bridge.service')
        self.assertEqual(audit[0]['requester'], 'tools-maintainer')
        self.assertTrue(audit[0]['timestamp'])

    def test_rejects_unit_not_in_allowlist_without_running_systemctl(self):
        called = []
        req_file = self.req_dir / 'req-unlisted.json'
        req_file.write_text(json.dumps({
            'id': 'req-unlisted',
            'unit': 'cointos-inference.service',
            'requester': 'tools-maintainer',
            'reason': 'unauthorized restart attempt',
        }), encoding='utf-8')

        processed = helper.poll_once(self.config, runner=lambda u: called.append(u))
        self.assertEqual(len(processed), 1)
        self.assertEqual(called, [])
        self.assertFalse(req_file.exists())

        result = json.loads((self.res_dir / 'req-unlisted.json').read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'rejected')
        self.assertEqual(result['decision'], 'rejected')
        self.assertIn('not in allowlist', result['error'])

        audit = self._audit_entries()
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]['decision'], 'rejected')
        self.assertEqual(audit[0]['unit'], 'cointos-inference.service')
        self.assertEqual(audit[0]['requester'], 'tools-maintainer')

    def test_rejects_unauthorized_requester_and_invalid_unit_syntax_and_symlinks(self):
        called = []
        (self.req_dir / 'req-bad-requester.json').write_text(json.dumps({
            'id': 'req-bad-requester',
            'unit': 'example-bridge.service',
            'requester': 'untrusted-agent',
        }), encoding='utf-8')
        (self.req_dir / 'req-flag-inject.json').write_text(json.dumps({
            'id': 'req-flag-inject',
            'unit': '--root=/tmp/bad.service',
            'requester': 'tools-maintainer',
        }), encoding='utf-8')
        (self.req_dir / 'req-malformed.json').write_text('{not-json', encoding='utf-8')
        target = self.root / 'outside.json'
        target.write_text('{}', encoding='utf-8')
        (self.req_dir / 'req-symlink.json').symlink_to(target)

        processed = helper.poll_once(self.config, runner=lambda u: called.append(u))
        self.assertEqual(len(processed), 4)
        self.assertEqual(called, [])
        for name in ('req-bad-requester', 'req-flag-inject', 'req-malformed', 'req-symlink'):
            res = json.loads((self.res_dir / f'{name}.json').read_text(encoding='utf-8'))
            self.assertEqual(res['status'], 'rejected', name)
        self.assertEqual(len(self._audit_entries()), 4)
        self.assertTrue(target.exists())


if __name__ == '__main__':
    unittest.main()
