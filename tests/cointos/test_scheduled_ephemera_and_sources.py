"""Fast unit tests for standalone scheduled ephemera, unit/process sources, and zero-awareness sandboxes."""
import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cointos import knowledge, scheduled_ephemera, service, sources, storage as dbs


class UnitAndProcessSourceTests(unittest.TestCase):
    def test_unit_state_baseline_and_change(self):
        with patch.object(sources, '_read_unit_state', return_value={'active_state': 'active', 'sub_state': 'running', 'main_pid': 42}):
            ev1, cur1 = sources.unit_state({'unit': 'demo.service'}, None, 100.0)
        self.assertEqual(ev1, [])
        self.assertEqual(cur1['last']['active_state'], 'active')

        with patch.object(sources, '_read_unit_state', return_value={'active_state': 'failed', 'sub_state': 'failed', 'main_pid': 0}):
            ev2, cur2 = sources.unit_state({'unit': 'demo.service'}, cur1, 105.0)
        self.assertEqual(len(ev2), 1)
        self.assertEqual(ev2[0]['type'], 'systemd.unit.changed')
        self.assertEqual(ev2[0]['payload']['active_state'], 'failed')

    def test_process_exit_detects_exit_and_pid_reuse(self):
        pid = os.getpid()
        ev1, cur1 = sources.process_exit({'pid': pid}, None, 100.0)
        self.assertEqual(ev1, [])
        self.assertFalse(cur1['finished'])

        with patch.object(sources, '_proc_start_ticks', return_value=cur1['start_ticks'] + 999):
            ev2, cur2 = sources.process_exit({'pid': pid}, cur1, 105.0)
        self.assertEqual(len(ev2), 1)
        self.assertEqual(ev2[0]['type'], 'process.exited')
        self.assertEqual(ev2[0]['payload']['reason'], 'pid_reused')
        self.assertTrue(cur2['finished'])


class ScheduledEphemeraAndSandboxTests(unittest.TestCase):
    def test_scheduled_priority_at_launch_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            with dbs.transaction(root) as db:
                dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': tmp})
            config = {'ephemera': 3, 'children_by_identity': {'alice': 8}}
            svc = {'root': root, 'config': {'priorities': config}}
            job = {'name': 'daily', 'brief': 'report', 'station_id': 'desk',
                   'backend': 'local', 'notify_identity': 'alice'}
            launches = []

            async def runtime(service, path, body=None):
                if path == 'backends':
                    return {'local': {'location': 'local'}}
                if path == 'instances':
                    self.assertFalse(body['compaction'])
                    launches.append(body['priority'])

            async def launch(operation):
                return await scheduled_ephemera.spawn_standalone(
                    svc, job, operation, runtime, lambda svc, key: operation,
                    lambda svc, station, *args, **kwargs: station)

            with patch.object(scheduled_ephemera.event_context, 'packet', return_value={'context': {}}):
                self.assertEqual(asyncio.run(launch('first'))['options']['priority'], 3)
                config['scheduled'] = 6
                self.assertEqual(asyncio.run(launch('first'))['options']['priority'], 3)
                self.assertEqual(asyncio.run(launch('second'))['options']['priority'], 6)
            self.assertEqual(launches, [3, 6])

    def test_standalone_scheduled_job_lifecycle_and_local_only_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            with dbs.transaction(root) as db:
                dbs.put(db, 'stations', 'work', {'id': 'work', 'directory': tmp, 'local_only': False})
                dbs.put(db, 'stations', 'private', {'id': 'private', 'directory': tmp, 'local_only': True})
            svc = {'root': root, 'config': {'default_local_backend': 'local'}}
            backends = {
                'local': {'mode': 'step', 'location': 'local', 'model': 'QFN'},
                'github-copilot/gemini-4-neon': {'mode': 'opencode', 'location': 'hosted', 'provider': 'github-copilot', 'model': 'gemini-4-neon'},
            }
            rec = scheduled_ephemera.create_or_update(svc, {
                'id': 'daily-6pm',
                'station': 'work',
                'backend': 'github-copilot/gemini-4-neon',
                'brief': 'Write the 6pm report.',
                'daily': '18:00',
                'timezone': 'UTC',
            }, backends)
            self.assertEqual(rec['backend'], 'github-copilot/gemini-4-neon')
            self.assertIsNone(rec['notify_identity'])
            self.assertEqual(len(scheduled_ephemera.list_jobs(root)), 1)

            paused = scheduled_ephemera.set_paused(root, 'daily-6pm', True)
            self.assertTrue(paused['paused'])
            resumed = scheduled_ephemera.set_paused(root, 'daily-6pm', False)
            self.assertFalse(resumed['paused'])

            with self.assertRaises(ValueError):
                scheduled_ephemera.create_or_update(svc, {
                    'id': 'bad-hosted', 'station': 'private',
                    'backend': 'github-copilot/gemini-4-neon',
                    'brief': 'Nope', 'daily': '18:00',
                }, backends)

            scheduled_ephemera.delete_job(root, 'daily-6pm')
            self.assertEqual(scheduled_ephemera.list_jobs(root), [])

    def test_zero_awareness_sandbox_hides_host_and_cointos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            svc = {'root': root, 'url': 'http://127.0.0.1:4222', 'token': 'tok', 'config': {'global_tree': str(Path.home() / '.knowledge')}}
            bound = service.station_binding(svc, {
                'directory': tmp,
                'sandbox': {'mode': 'bwrap-airgap', 'network': 'none'},
            }, 'inst-sb', Path(tmp) / '.knowledge')
            self.assertNotIn('knowledgetrees', bound.get('mcp', {}))
            self.assertNotIn('cointos', bound.get('mcp', {}))
            self.assertNotIn('cointos', bound.get('mcp', {}))
            self.assertNotIn('knowledge_read', bound)

            startup_text = knowledge.startup(Path(tmp), {'sandbox': {'mode': 'bwrap-airgap'}, 'context': 'Help external users.'}, Path.home() / '.knowledge')
            self.assertIn('/workspace', startup_text)
            self.assertNotIn('David', startup_text)
            self.assertNotIn('halomit', startup_text)
            self.assertNotIn('CointOS', startup_text)


if __name__ == '__main__':
    unittest.main()
