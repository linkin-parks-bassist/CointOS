"""Tests for the bounded 1-shot idle-completion nudge on explicit-completion ephemera."""
import contextlib
import tempfile
import time
import unittest
from unittest import mock
from cointos import service, storage as dbs


class EphemeralCompletionNudgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = dbs.initialize(self.temp.name)
        self.svc = {'root': self.root, 'config': {'ephemeral_idle_nudge_seconds': 15.0}}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'st', {'id': 'st', 'directory': self.temp.name})
            dbs.put(db, 'identities', 'parent', {
                'id': 'parent', 'instance': 'exec_parent', 'state': 'active', 'station': 'st',
                'backend': 'local', 'backend_location': 'local', 'definition': {},
            })
            dbs.put(db, 'ephemera', 'job_1', {
                'id': 'job_1', 'parent': 'parent', 'origin': 'job_1', 'station': 'st',
                'state': 'idle', 'completion': 'explicit', 'request': 'job_req_1',
            })
            dbs.put(db, 'job_lifecycle_observations', 'job_1', {'phase': 'idle', 'revision': 1})
        self.inputs = []

    async def test_nudge_fires_once_after_grace_period_and_never_loops(self):
        completed_at = time.time() - 5.0

        async def fake_runtime(_svc, path, body=None):
            if path == 'instances/job_1/status':
                return {
                    'instance': {'id': 'job_1', 'state': 'idle'},
                    'phase': 'idle',
                    'revision': 2,
                    'requests': [{'id': 'job_req_1', 'state': 'complete', 'completed_at': completed_at}],
                }
            if path == 'instances/job_1/inputs':
                self.inputs.append(body)
                return {'ok': True}
            return {}

        with mock.patch.object(service, 'runtime', side_effect=fake_runtime):
            # Inside 15s grace period: no nudge yet.
            await service.tick(self.svc, poll=False, reconcile_runtime=False)
            self.assertEqual(self.inputs, [])

            # Past 15s grace period: fires exactly once.
            completed_at = time.time() - 20.0
            await service.tick(self.svc, poll=False, reconcile_runtime=False)
            self.assertEqual(len(self.inputs), 1)
            self.assertEqual(self.inputs[0]['id'], 'complete_nudge_job_1')
            self.assertEqual(self.inputs[0]['mode'], 'inject')
            self.assertIn('complete_job', self.inputs[0]['text'])

            # Subsequent ticks never re-nudge the same incarnation.
            await service.tick(self.svc, poll=False, reconcile_runtime=False)
            self.assertEqual(len(self.inputs), 1)

        with contextlib.closing(dbs.connect(self.root)) as db:
            job = dbs.require(db, 'ephemera', 'job_1')
        self.assertTrue(job.get('completion_nudge_sent'))

    async def test_nudge_skips_waiting_and_start_waiting_and_evaluators(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'job_wait', {
                'id': 'job_wait', 'parent': 'parent', 'origin': 'job_wait', 'station': 'st',
                'state': 'idle', 'completion': 'explicit', 'request': 'req_w', 'start_waiting': True,
            })
            dbs.put(db, 'ephemera', 'job_eval', {
                'id': 'job_eval', 'parent': 'parent', 'origin': 'job_eval', 'station': 'st',
                'state': 'idle', 'completion': 'explicit', 'request': 'req_e', 'condition': 'check x',
            })

        async def fake_runtime(_svc, path, body=None):
            if path.endswith('/status'):
                ident = path.split('/')[1]
                phase = 'waiting' if ident == 'job_1' else 'idle'
                req_id = {'job_1': 'job_req_1', 'job_wait': 'req_w', 'job_eval': 'req_e'}[ident]
                return {
                    'instance': {'id': ident, 'state': phase},
                    'phase': phase,
                    'revision': 2,
                    'requests': [{'id': req_id, 'state': 'complete', 'completed_at': time.time() - 60.0}],
                }
            if path.endswith('/inputs'):
                self.inputs.append((path, body))
                return {'ok': True}
            return {}

        with mock.patch.object(service, 'runtime', side_effect=fake_runtime):
            await service.tick(self.svc, poll=False, reconcile_runtime=False)
        self.assertEqual(self.inputs, [])


if __name__ == '__main__':
    unittest.main()
