"""Per-instance operations must not deserialize retained global prompt history."""
import tracemalloc
import unittest
from unittest.mock import patch

from cointos_scheduler import execution_status, injection, service, store
from tests.scheduler import test_wait_admission as fixtures


class RequestReadBounds(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.WaitAdmission.asyncSetUp
    status = fixtures.WaitAdmission.status

    def seed_history(self):
        with store.transaction(self.svc['root']) as db:
            for index in range(64):
                store.put(db, 'requests', 'old-' + str(index), {
                    'id': 'old-' + str(index), 'instance': 'other', 'state': 'complete',
                    'text': 'x' * 131072, 'history': [{'content': 'retained'}],
                })
            store.put(db, 'requests', 'own-old', {
                'id': 'own-old', 'instance': 'job', 'state': 'complete',
                'text': 'x' * 131072,
            })

    async def test_dashboard_summary_matches_status_without_request_content(self):
        self.seed_history()
        with store.transaction(self.svc['root']) as db:
            expected = execution_status.snapshot(db, 'job')
            views = execution_status.summaries(db, ['job', 'missing'])
        self.assertEqual(set(views), {'job'})
        view = views['job']
        self.assertEqual(view['phase'], expected['phase'])
        self.assertEqual(view['revision'], expected['revision'])
        self.assertEqual(view['running'], ['active'])
        self.assertEqual(view['counts'], {'complete': 1, 'running': 1})
        self.assertNotIn('own-old', str(view))
        self.assertNotIn('Generated original job', str(view))

    async def test_control_filters_history_before_decoding(self):
        self.seed_history()
        original = store.all_records

        def guarded(db, kind):
            self.assertNotEqual(kind, 'requests', 'global request history must not be decoded')
            return original(db, kind)

        with patch.object(store, 'all_records', side_effect=guarded):
            tracemalloc.start()
            try:
                await service.control(self.svc, 'job', 'stop', 'stop')
                await service.control(self.svc, 'job', 'resume', 'resume')
                await service.control(self.svc, 'job', 'complete', 'complete', result='done')
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
        # The unrelated ledger exceeds 8 MiB; even one global decode exceeds this.
        self.assertLess(peak, 2 * 1024 * 1024)
        with store.transaction(self.svc['root']) as db:
            self.assertEqual(store.require(db, 'requests', 'active')['state'], 'cancelled')
            self.assertEqual(store.require(db, 'requests', 'own-old')['state'], 'complete')
            self.assertEqual(store.require(db, 'requests', 'old-0')['state'], 'complete')

    async def test_wait_rereads_queued_payload_before_mutation(self):
        # Retained history is irrelevant here because any global scan fails; the
        # 8 MiB ledger stays with the memory-bound test so this scenario stays quick.
        service.submit_input(self.svc, 'job', {
            'id': 'wake', 'text': 'preserve this queued payload', 'mode': 'queue',
        })
        with patch.object(store, 'all_records', side_effect=AssertionError('global scan')):
            await service.control(self.svc, 'job', 'wait', 'wait', after_requests=['active'])
        with store.transaction(self.svc['root']) as db:
            wake = store.require(db, 'requests', 'wake')
            self.assertEqual(wake['text'], 'preserve this queued payload')
            self.assertEqual(wake['mode'], 'inject')
            self.assertEqual(wake['requested_mode'], 'queue')
            self.assertTrue(wake['wakes_wait'])
            metadata = store.request_metadata(db, 'job')
            self.assertTrue(all('text' not in row and 'history' not in row for row in metadata))

    async def test_injection_reads_only_owned_live_requests(self):
        with store.transaction(self.svc['root']) as db:
            for ident, owner, state in [
                ('wake', 'job', 'queued'), ('other-wake', 'other', 'queued'),
                ('old-wake', 'job', 'complete'),
            ]:
                store.put(db, 'requests', ident, {
                    'id': ident, 'instance': owner, 'state': state,
                    'mode': 'inject', 'admitted_at': 10, 'text': 'generated',
                })
        self.svc['input_notices'].add('job')
        with patch.object(store, 'all_records', side_effect=AssertionError('global scan')):
            self.assertEqual(injection.pending(self.svc, {'id': 'job', 'active_request': 'active'}, 5), ['wake'])

    async def test_wait_gate_checks_metadata_without_prompt_payloads(self):
        self.seed_history()
        with store.transaction(self.svc['root']) as db:
            instance = store.require(db, 'instances', 'job')
            instance.update(blocking_wait=True, awaiting_event=True, wait_after_requests=['active'])
            store.put(db, 'instances', 'job', instance)
            store.put(db, 'requests', 'admitted', {
                'id': 'admitted', 'instance': 'job', 'state': 'complete',
                'admitted_at': 10, 'text': 'x' * 131072,
            })
        from unittest.mock import Mock
        request = Mock()
        request.transport.is_closing.return_value = False
        with patch.object(store, 'all_records', side_effect=AssertionError('global scan')):
            self.assertFalse(await service._wait_for_input(self.svc, 'job', request))
        self.assertFalse(self.status()['instance'].get('blocking_wait'))
