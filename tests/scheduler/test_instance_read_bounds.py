"""Controller metadata reads exclude retained seeds without truncating mutations."""
import contextlib
import unittest
from unittest.mock import Mock, patch

from aiohttp import web

from cointos_scheduler import service, store
from tests.scheduler import test_wait_admission as fixtures

ENSURE_WORKER = service.ensure_worker
SEED = [{'role': 'user', 'content': 'retained-seed-sentinel:' + 'x' * 262144}]


class InstanceReadBounds(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.WaitAdmission.asyncSetUp

    def seed(self, *, state='stopped', legacy=False):
        with store.transaction(self.svc['root']) as db:
            instance = store.require(db, 'instances', 'job')
            instance.update(history=SEED, state=state)
            if legacy:
                instance['station']['local_only'] = False
            store.put(db, 'instances', 'job', instance)

    def reject_seed_decode(self, body, *args, **kwargs):
        self.assertNotIn('retained-seed-sentinel:', body)
        return self.loads(body, *args, **kwargs)

    async def test_metadata_and_quiet_controller_checks_do_not_decode_seed(self):
        self.seed()
        self.loads = store.json.loads
        with patch.object(store.json, 'loads', side_effect=self.reject_seed_decode):
            with contextlib.closing(store.connect(self.svc['root'])) as db:
                self.assertNotIn('history', store.require_instance_metadata(db, 'job'))
                self.assertNotIn('history', store.instance_metadata(db)[0])
                with self.assertRaises(KeyError):
                    store.require_instance_metadata(db, 'missing')
            ENSURE_WORKER(self.svc, {'id': 'job'})
            self.assertIsNone(service._prepare_backend_refresh(self.svc, 'job'))
        with contextlib.closing(store.connect(self.svc['root'])) as db:
            self.assertEqual(store.require(db, 'instances', 'job')['history'], SEED)

    async def test_legacy_station_migration_preserves_seed(self):
        self.seed(legacy=True)
        with patch.object(store, 'all_records', side_effect=AssertionError('full ledger')):
            service.migrate_local_only(self.svc['root'])
        with contextlib.closing(store.connect(self.svc['root'])) as db:
            instance = store.require(db, 'instances', 'job')
        self.assertEqual(instance['history'], SEED)
        self.assertNotIn('local_only', instance['station'])

    async def test_authentication_does_not_decode_unmatched_seeds(self):
        self.seed()
        self.loads = store.json.loads
        request = Mock(headers={'Authorization': 'Bearer generated-invalid-credential'})
        with patch.object(store.json, 'loads', side_effect=self.reject_seed_decode):
            with self.assertRaises(web.HTTPForbidden):
                await service.inference(request, self.svc)

    async def test_backend_refresh_reloads_seed_before_mutating_instance(self):
        # A dormant instance is skipped before backend reconciliation, so refresh
        # a resumable one to exercise the seed-preserving mutation path.
        self.seed(state='idle')
        self.svc['config']['backends']['fixture']['model'] = 'fixture-updated'
        prepared = service._prepare_backend_refresh(self.svc, 'job')
        self.assertIsNotNone(prepared)
        _, fault, backend, changed = prepared
        service._finish_backend_refresh(self.svc, 'job', changed, fault, backend)
        with contextlib.closing(store.connect(self.svc['root'])) as db:
            self.assertEqual(store.require(db, 'instances', 'job')['history'], SEED)
