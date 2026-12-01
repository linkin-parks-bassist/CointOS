"""Fast functional regression tests for H14 (single-file watch deletion via direct API) and H15 (mixed timer schedules)."""
import contextlib
from pathlib import Path
import tempfile
import unittest

from aiohttp import ClientSession
from cointos import service, sources, storage as dbs
from tests.cointos.test_events import start


class SourceHandoffFixesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='source-handoff-fixes-', dir='/tmp/opencode')
        self.root = Path(self.tmp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        token_file = self.root / 'runtime.token'
        token_file.write_text('runtime-token\n')
        app = service.application(
            self.root / 'state',
            {
                'scheduler_url': 'http://127.0.0.1:1',
                'scheduler_token_file': str(token_file),
                'poll_seconds': 0.05,
                'runtime_sync_seconds': 60,
            },
            'http://127.0.0.1:0',
        )
        self.svc = app['service']
        self.runner, self.url = await start(app)
        self.headers = {'Authorization': 'Bearer ' + self.svc['token']}

    async def asyncTearDown(self):
        await self.runner.cleanup()
        self.tmp.cleanup()

    async def _post(self, path, body):
        async with ClientSession(headers=self.headers) as client:
            async with client.post(self.url + path, json=body) as resp:
                return resp.status, await resp.json()

    async def test_h14_direct_api_single_file_watch_emits_deleted(self):
        target = self.work / 'watch.txt'
        target.write_text('initial')

        status, _ = await self._post('/streams', {'id': 'files'})
        self.assertEqual(status, 200)
        status, saved = await self._post('/sources', {
            'id': 'single-watch',
            'kind': 'filesystem',
            'path': str(target),
            'stream': 'files',
        })
        self.assertEqual(status, 200)
        self.assertTrue(saved.get('file'))

        # Baseline poll.
        await service.poll_source(self.svc, saved)

        # Delete watched file -> must emit file.deleted without FileNotFoundError.
        target.unlink()
        await service.poll_source(self.svc, saved)

        # Subsequent poll while still absent -> must remain healthy with no duplicate events.
        await service.poll_source(self.svc, saved)

        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            events = dbs.events(db, 'files')
            src_status = dbs.get(db, 'source_status', 'single-watch')

        self.assertEqual([e['type'] for e in events], ['file.deleted'])
        self.assertEqual(events[0]['payload']['path'], str(target.resolve()))
        self.assertTrue(src_status['ok'])

    def test_h14_sources_files_direct_single_file_deletion_without_file_flag(self):
        target = self.work / 'direct.txt'
        target.write_text('hello')
        cfg = {'kind': 'filesystem', 'path': str(target)}
        obs1, cur1 = sources.files(cfg, None, 100.0)
        self.assertEqual(obs1, [])
        target.unlink()
        obs2, cur2 = sources.files(cfg, cur1, 101.0)
        self.assertEqual([o['type'] for o in obs2], ['file.deleted'])
        obs3, _ = sources.files(cfg, cur2, 102.0)
        self.assertEqual(obs3, [])

    async def test_h15_direct_api_rejects_mixed_timer_schedules(self):
        status, _ = await self._post('/streams', {'id': 'timers'})
        self.assertEqual(status, 200)

        mixed_payloads = [
            {'id': 'mix-at-every', 'kind': 'timer', 'stream': 'timers', 'at': 100.0, 'every_seconds': 10.0},
            {'id': 'mix-at-daily', 'kind': 'timer', 'stream': 'timers', 'at': 100.0, 'daily': '09:00', 'timezone': 'UTC'},
            {'id': 'mix-cron-every', 'kind': 'timer', 'stream': 'timers', 'cron': '0 9 * * *', 'every_seconds': 60, 'timezone': 'UTC'},
        ]
        for payload in mixed_payloads:
            status, body = await self._post('/sources', payload)
            self.assertEqual(status, 400, payload['id'])
            self.assertIn('error', body)

        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            self.assertEqual(dbs.objects(db, 'sources'), [])

    def test_h15_sources_timer_rejects_mixed_schedules_and_single_schedules_advance(self):
        with self.assertRaises(ValueError):
            sources.timer({'kind': 'timer', 'at': 100.0, 'every_seconds': 10.0}, None, 115.0)
        with self.assertRaises(ValueError):
            sources.timer({'kind': 'timer', 'at': 100.0, 'daily': '09:00', 'timezone': 'UTC'}, None, 115.0)

        # Valid recurring timer advances without replay.
        obs1, cur1 = sources.timer({'kind': 'timer', 'every_seconds': 10.0}, {'next': 100.0}, 115.0)
        self.assertEqual([o['key'] for o in obs1], ['100.0', '110.0'])
        obs2, _ = sources.timer({'kind': 'timer', 'every_seconds': 10.0}, cur1, 116.0)
        self.assertEqual(obs2, [])


if __name__ == '__main__':
    unittest.main()
