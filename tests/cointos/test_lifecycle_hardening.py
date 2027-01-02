"""Generated lifecycle & job_lifecycle audit tests covering handoffs, restarts,
duplicate-phase deduplication, no-respawn preservation, explicit holds/stops, and deadend removal."""
import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cointos import job_lifecycle, lifecycle, service as svc_mod, storage as dbs


class ScriptedRuntime:
    """In-memory scripted runtime API matching service.runtime(service, action, body)."""

    def __init__(self):
        self.instances = {}
        self.requests = {}
        self.transcripts = {}
        self.events = []
        self.calls = []
        self.fail_next = {}

    async def api(self, service, action, body=None):
        self.calls.append((action, body))
        if action in self.fail_next and self.fail_next[action]:
            err = self.fail_next[action].pop(0)
            raise err
        if action.startswith('events?'):
            params = dict(part.split('=', 1) for part in action.split('?', 1)[1].split('&'))
            kind = params.get('kind')
            after = int(params.get('after', '0'))
            return [e for e in self.events if e['kind'] == kind and e['seq'] > after]
        if action == 'instances' and body is not None:
            ident = body['id']
            if ident in self.instances:
                raise ValueError('HTTP 409 instance already exists')
            self.instances[ident] = {**body, 'state': 'idle', 'exhausted': False}
            self.requests.setdefault(ident, [])
            return self.instances[ident]
        parts = action.split('/')
        if parts[0] == 'instances' and len(parts) == 2:
            ident = parts[1]
            if ident not in self.instances:
                raise ValueError('HTTP 404 instance not found')
            return dict(self.instances[ident])
        if parts[0] == 'instances' and len(parts) == 3:
            ident, sub = parts[1], parts[2]
            if ident not in self.instances:
                raise ValueError('HTTP 404 instance not found')
            if sub == 'transcript':
                if ident not in self.transcripts:
                    raise ValueError('HTTP 404 transcript not found')
                return dict(self.transcripts[ident])
            if sub == 'requests':
                return [dict(r) for r in self.requests.get(ident, [])]
            if sub == 'inputs':
                existing = [r for r in self.requests.setdefault(ident, []) if r['id'] == body['id']]
                if not existing:
                    self.requests[ident].append({**body, 'state': 'queued'})
                return {'accepted': True, 'id': body['id']}
            if sub == 'pause':
                self.instances[ident]['state'] = 'paused'
                return dict(self.instances[ident])
            if sub == 'resume':
                self.instances[ident]['state'] = 'idle'
                return dict(self.instances[ident])
            if sub == 'stop':
                self.instances[ident]['state'] = 'stopped'
                return dict(self.instances[ident])
        raise ValueError(f'unexpected scripted runtime call: {action}')


def _make_service(root):
    root = dbs.initialize(root)
    return {
        'root': root,
        'config': {'scheduler_url': 'http://scripted.local', 'poll_seconds': 0.05},
        'url': 'http://events.local',
        'token': 'test-token',
        'runtime_token': 'rt-token',
    }


def _seed_identity(root, ident='alice', instance='exec_alice_1', state='active', privacy=None):
    station = {'id': 'desk', 'directory': str(root), 'tools': ['read']}
    private_tree = root / 'identities' / ident / 'knowledge'
    private_tree.mkdir(parents=True, exist_ok=True)
    defn = {'id': ident, 'station': 'desk', 'backend': 'local', 'context': 'generated identity'}
    if privacy is not None:
        defn['privacy'] = privacy
    identity = {
        'id': ident,
        'definition': defn,
        'instance': instance,
        'station': 'desk',
        'backend': 'local',
        'backend_location': 'local',
        'local_only': False,
        'private_tree': str(private_tree),
        'publish': ['*'],
        'state': state,
        'compaction': True,
    }
    with dbs.transaction(root) as db:
        dbs.put(db, 'stations', 'desk', station)
        dbs.put(db, 'identities', ident, identity)
        dbs.put(db, 'actors', instance, {'execution': instance, 'identity': ident, 'ephemeral': False})
        lifecycle.ensure_subscriptions(db)
    return identity


def _seed_ephemeral(root, job_id='job_1', origin=None, parent='alice', state='running', notify_parent=True):
    origin = origin or job_id
    record = {
        'id': job_id,
        'origin': origin,
        'parent': parent,
        'station': 'desk',
        'backend': 'local',
        'backend_location': 'local',
        'notify_parent': notify_parent,
        'state': state,
        'request': 'req_' + job_id,
        'input': {'id': 'req_' + job_id, 'text': 'Original durable job brief'},
        'options': {'policy': {}, 'priority': 0, 'weight': 1, 'instructions': 'Do job', 'notify_parent': notify_parent},
    }
    with dbs.transaction(root) as db:
        dbs.put(db, 'ephemera', job_id, record)
        dbs.put(db, 'actors', job_id, {'execution': job_id, 'identity': parent, 'ephemeral': True})
        job_lifecycle.ensure(db, record)
        lifecycle.ensure_subscriptions(db)
    return record


def _binding(service, station, ident, private_tree=None):
    return {'directory': station['directory'], 'tools': station.get('tools', [])}


def _execution(service, label):
    return 'exec_' + dbs.digest(label)[:12]


class LifecycleHardeningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = _make_service(Path(self.tmp.name))
        self.rt = ScriptedRuntime()
        self.packet_patch = mock.patch(
            'cointos.lifecycle.context.packet',
            side_effect=lambda folder, defn, events, ev, gt, **_kw: {'text': 'projected:' + ev['id']},
        )
        self.cfg_patch = mock.patch(
            'cointos.lifecycle.context.configuration',
            return_value=({'compaction': True}, None),
        )
        self.packet_patch.start()
        self.cfg_patch.start()

    def tearDown(self):
        self.packet_patch.stop()
        self.cfg_patch.stop()
        self.tmp.cleanup()

    def _pending_deliveries(self):
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            return [dict(r) for r in db.execute("SELECT * FROM deliveries WHERE status='pending' ORDER BY rowid")]

    def _all_deliveries(self):
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            return [dict(r) for r in db.execute('SELECT * FROM deliveries ORDER BY rowid')]

    def _event(self, event_id):
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            return dbs.event(db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone())

    def test_ensure_subscriptions_preserves_stream_policy_no_respawn_and_origin_ephemera(self):
        _seed_identity(self.svc['root'], 'alice', 'exec_alice_1')
        _seed_ephemeral(self.svc['root'], 'job_1', origin='job_1', parent='alice')

        with dbs.transaction(self.svc['root']) as db:
            # Customize agent.lifecycle stream policy
            dbs.put(db, 'streams', 'agent.lifecycle', {'id': 'agent.lifecycle', 'delivery_mode': 'queue'})
            # Delete alice's exhaustion subscription (configured no-respawn)
            db.execute("DELETE FROM objects WHERE kind='subscriptions' AND id='exhaustion.alice'")
            # Disable job_1's exhaustion subscription (configured no-respawn)
            sub = dbs.require(db, 'subscriptions', 'exhaustion.job_1')
            sub['enabled'] = False
            dbs.put(db, 'subscriptions', 'exhaustion.job_1', sub)
            # Insert an uninitialized successor job_2 pointing to origin job_1
            dbs.put(db, 'ephemera', 'job_2', {
                'id': 'job_2', 'origin': 'job_1', 'parent': 'alice', 'previous': 'job_1', 'state': 'running',
            })
            # Re-run ensure_subscriptions
            lifecycle.ensure_subscriptions(db)

            # Stream policy preserved
            self.assertEqual(dbs.require(db, 'streams', 'agent.lifecycle')['delivery_mode'], 'queue')
            # Deleted no-respawn subscription NOT resurrected
            self.assertIsNone(dbs.get(db, 'subscriptions', 'exhaustion.alice'))
            # Disabled no-respawn subscription NOT re-enabled
            self.assertFalse(dbs.require(db, 'subscriptions', 'exhaustion.job_1')['enabled'])
            # Origin job_1 record NOT clobbered by successor job_2!
            origin_rec = dbs.require(db, 'ephemera', 'job_1')
            self.assertEqual(origin_rec['id'], 'job_1')
            self.assertEqual(dbs.require(db, 'ephemera', 'job_2')['id'], 'job_2')
            self.assertTrue(dbs.require(db, 'ephemera', 'job_2')['lifecycle_initialized'])

    def test_job_lifecycle_ensure_does_not_clobber_stored_successor_with_stale_copy(self):
        _seed_identity(self.svc['root'], 'alice', 'exec_alice_1')
        _seed_ephemeral(self.svc['root'], 'job_1', origin='job_1', parent='alice')
        with dbs.transaction(self.svc['root']) as db:
            rec = dbs.require(db, 'ephemera', 'job_1')
            rec['successor'] = 'job_2'
            rec['result'] = {'output': 'keep-me'}
            dbs.put(db, 'ephemera', 'job_1', rec)
            # Call ensure with a stale partial dict
            stale = {'id': 'job_1', 'origin': 'job_1', 'parent': 'alice', 'state': 'running'}
            job_lifecycle.ensure(db, stale)
            after = dbs.require(db, 'ephemera', 'job_1')
            self.assertEqual(after['successor'], 'job_2')
            self.assertEqual(after['result'], {'output': 'keep-me'})
            self.assertTrue(after['lifecycle_channel_initialized'])

    async def test_poll_and_consume_share_canonical_operation_id_no_duplicates(self):
        _seed_identity(self.svc['root'], 'alice', 'exec_alice_1')
        _seed_ephemeral(self.svc['root'], 'job_1', origin='job_1', parent='alice')
        record = {
            'seq': 7,
            'owner': 'job_1',
            'kind': 'context.exhausted',
            'at': 100.0,
            'data': {'reason': 'context_limit', 'transcript_available': True},
        }
        self.rt.events.append(record)

        # First consume via push path, then poll via poll path
        self.assertTrue(lifecycle.consume(self.svc, record, svc_mod.publish_tx))
        await lifecycle.poll(self.svc, self.rt.api, svc_mod.publish_tx)

        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            life_events = dbs.events(db, 'agent.lifecycle')
            job_events = dbs.events(db, 'agent.lifecycle.job_1')
        self.assertEqual(len(life_events), 1)
        self.assertEqual(life_events[0]['type'], 'context.exhausted')
        self.assertEqual(life_events[0]['payload']['job'], 'job_1')
        self.assertEqual(len(job_events), 1)
        self.assertEqual(job_events[0]['type'], 'ephemeral.exhausted')
        # Exactly one respawn delivery and one parent job lifecycle delivery
        deliveries = self._all_deliveries()
        self.assertEqual(len([d for d in deliveries if d['subscription'] == 'exhaustion.job_1']), 1)
        self.assertEqual(len([d for d in deliveries if d['subscription'] == 'job.lifecycle.job_1']), 1)

    async def test_request_requeued_projects_restart_cause_to_job_lifecycle(self):
        _seed_identity(self.svc['root'], 'alice', 'exec_alice_1')
        _seed_ephemeral(self.svc['root'], 'job_1', origin='job_1', parent='alice')
        record = {
            'seq': 9,
            'owner': 'job_1',
            'kind': 'request.requeued',
            'at': 100.0,
            'data': {
                'id': 'req_job_1',
                'request': 'req_job_1',
                'previous_request': 'req_job_1',
                'previous_execution': 'job_1',
                'execution': 'job_1',
                'cause': 'scheduler_restart',
                'reason': 'scheduler_restart',
            },
        }
        self.assertTrue(lifecycle.consume(self.svc, record, svc_mod.publish_tx))
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            generic = [e for e in dbs.events(db, 'agent.lifecycle')
                       if e['type'] == 'execution.request.requeued']
            job_events = [e for e in dbs.events(db, 'agent.lifecycle.job_1')
                          if e['type'] == 'ephemeral.requeued']
        self.assertEqual(len(generic), 1)
        self.assertEqual(generic[0]['payload']['cause'], 'scheduler_restart')
        self.assertEqual(generic[0]['payload']['previous_execution'], 'job_1')
        self.assertEqual(generic[0]['payload']['previous_request'], 'req_job_1')
        self.assertEqual(generic[0]['payload']['job'], 'job_1')
        self.assertEqual(len(job_events), 1)
        details = job_events[0]['payload']['details']
        self.assertEqual(job_events[0]['payload']['execution'], 'job_1')
        self.assertEqual(job_events[0]['payload']['job'], 'job_1')
        self.assertEqual(details['cause'], 'scheduler_restart')
        self.assertEqual(details['previous_execution'], 'job_1')
        self.assertEqual(details['previous_request'], 'req_job_1')
        self.assertEqual(details['reason'], 'scheduler_restart')

    async def test_transcript_unavailable_flag_reconciles_against_runtime_and_does_not_deadlock(self):
        _seed_identity(self.svc['root'], 'alice', 'exec_alice_1')
        self.rt.instances['exec_alice_1'] = {'id': 'exec_alice_1', 'state': 'exhausted', 'exhausted': True, 'backend': 'local'}
        self.rt.requests['exec_alice_1'] = [{'id': 'req_pending_1', 'state': 'queued', 'text': 'Unfinished user work'}]
        # Transcript is genuinely 404 in runtime AND stale event says transcript_available=False
        self.rt.events.append({
            'seq': 1, 'owner': 'exec_alice_1', 'kind': 'context.exhausted', 'at': 10.0,
            'data': {'transcript_available': False},
        })
        await lifecycle.poll(self.svc, self.rt.api, svc_mod.publish_tx)
        row = self._pending_deliveries()[0]
        ev = self._event(row['event'])

        await lifecycle.respawn(self.svc, row, ev, {}, self.rt.api, None, _binding, _execution)

        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            alice = dbs.require(db, 'identities', 'alice')
            prev = dbs.require(db, 'previous_transcripts', 'exec_alice_1')
        self.assertNotEqual(alice['instance'], 'exec_alice_1')
        saved = json.loads(Path(prev['path']).read_text())
        self.assertEqual(saved['format'], 'unavailable')
        self.assertIn('predecessor transcript unavailable', saved['warning'])
        self.assertEqual(saved['unfinished_inputs'][0]['id'], 'req_pending_1')
        # Continuation visibly warns the replacement agent
        admitted = self.rt.requests[alice['instance']][0]
        self.assertIn('predecessor transcript was unavailable', admitted['text'])
        self.assertEqual(self._all_deliveries()[0]['status'], 'accepted')

    async def test_transient_transcript_outage_retries_then_succeeds(self):
        _seed_identity(self.svc['root'], 'alice', 'exec_alice_1')
        self.rt.instances['exec_alice_1'] = {'id': 'exec_alice_1', 'state': 'exhausted', 'exhausted': True, 'backend': 'local'}
        self.rt.transcripts['exec_alice_1'] = {'format': 'v1', 'messages': [{'text': 'real transcript'}]}
        self.rt.requests['exec_alice_1'] = []
        self.rt.fail_next['instances/exec_alice_1/transcript'] = [RuntimeError('HTTP 503 runtime busy')]

        self.rt.events.append({'seq': 1, 'owner': 'exec_alice_1', 'kind': 'context.exhausted', 'at': 10.0, 'data': {}})
        await lifecycle.poll(self.svc, self.rt.api, svc_mod.publish_tx)
        row = self._pending_deliveries()[0]
        ev = self._event(row['event'])

        with self.assertRaises(RuntimeError):
            await lifecycle.respawn(self.svc, row, ev, {}, self.rt.api, None, _binding, _execution)
        # Delivery still pending, retries cleanly when runtime recovers
        await lifecycle.respawn(self.svc, row, ev, {}, self.rt.api, None, _binding, _execution)
        self.assertEqual(self._all_deliveries()[0]['status'], 'accepted')

    async def test_crash_after_bound_and_old_deleted_recovers_cleanly_without_recreating(self):
        _seed_identity(self.svc['root'], 'alice', 'exec_alice_1')
        self.rt.instances['exec_alice_1'] = {'id': 'exec_alice_1', 'state': 'exhausted', 'exhausted': True, 'backend': 'local'}
        self.rt.transcripts['exec_alice_1'] = {'format': 'v1', 'messages': []}
        self.rt.requests['exec_alice_1'] = []
        # Simulate crash right at instances/exec_alice_1/stop
        self.rt.fail_next['instances/exec_alice_1/stop'] = [RuntimeError('connection reset during stop')]

        self.rt.events.append({'seq': 2, 'owner': 'exec_alice_1', 'kind': 'context.exhausted', 'at': 10.0, 'data': {}})
        await lifecycle.poll(self.svc, self.rt.api, svc_mod.publish_tx)
        row = self._pending_deliveries()[0]
        ev = self._event(row['event'])

        with self.assertRaises(RuntimeError):
            await lifecycle.respawn(self.svc, row, ev, {}, self.rt.api, None, _binding, _execution)

        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            receipt = dbs.require(db, 'respawns', ev['id'])
            self.assertEqual(receipt['state'], 'bound')
            new_exec = receipt['execution']

        # Before restart, suppose runtime already reaped exec_alice_1 (404)
        del self.rt.instances['exec_alice_1']
        calls_before = len(self.rt.calls)
        await lifecycle.respawn(self.svc, row, ev, {}, self.rt.api, None, _binding, _execution)

        # Must NOT have re-called POST instances (which would 409)
        retry_calls = [c[0] for c in self.rt.calls[calls_before:]]
        self.assertNotIn('instances', retry_calls)
        self.assertEqual(self._all_deliveries()[0]['status'], 'accepted')
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            self.assertEqual(dbs.require(db, 'respawns', ev['id'])['state'], 'accepted')
            self.assertEqual(dbs.require(db, 'identities', 'alice')['instance'], new_exec)

    async def test_ephemeral_hold_during_replacement_resumes_child_on_parent_resume(self):
        _seed_identity(self.svc['root'], 'alice', 'exec_alice_1')
        _seed_ephemeral(self.svc['root'], 'job_1', origin='job_1', parent='alice')
        self.rt.instances['job_1'] = {'id': 'job_1', 'state': 'exhausted', 'exhausted': True, 'backend': 'local'}
        self.rt.transcripts['job_1'] = {'format': 'v1', 'messages': []}
        self.rt.requests['job_1'] = []  # Also exercises fallback to ephemera.input.text!

        self.rt.events.append({'seq': 3, 'owner': 'job_1', 'kind': 'context.exhausted', 'at': 10.0, 'data': {}})
        await lifecycle.poll(self.svc, self.rt.api, svc_mod.publish_tx)
        row = [d for d in self._pending_deliveries() if d['subscription'] == 'exhaustion.job_1'][0]
        ev = self._event(row['event'])

        async def fake_spawn(service, identity, text, operation, **kwargs):
            new_id = _execution(service, 'ephemeral:' + identity + ':' + operation)
            self.rt.instances[new_id] = {'id': new_id, 'state': 'idle', 'exhausted': False, 'backend': 'local'}
            with dbs.transaction(service['root']) as db:
                dbs.put(db, 'ephemera', new_id, {
                    'id': new_id, 'origin': 'job_1', 'parent': identity, 'previous': 'job_1', 'state': 'running',
                })
                # Simulate operator applying hereditary pause to parent RIGHT AFTER spawn returns
                parent = dbs.require(db, 'identities', identity)
                parent['state'] = 'paused'
                parent['hereditary_pause'] = True
                dbs.put(db, 'identities', identity, parent)
            return {'id': new_id}

        with self.assertRaises(ValueError) as ctx:
            await lifecycle.respawn(self.svc, row, ev, {}, self.rt.api, fake_spawn, _binding, _execution)
        self.assertIn('hold retained', str(ctx.exception))

        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            receipt = dbs.require(db, 'respawns', ev['id'])
            new_id = receipt['execution']
            self.assertTrue(receipt['paused_for_hold'])
        self.assertEqual(self.rt.instances[new_id]['state'], 'paused')

        # Operator resumes parent identity
        with dbs.transaction(self.svc['root']) as db:
            parent = dbs.require(db, 'identities', 'alice')
            parent['state'] = 'active'
            parent.pop('hereditary_pause', None)
            dbs.put(db, 'identities', 'alice', parent)

        # Next tick retries respawn -> MUST resume the paused child and complete!
        await lifecycle.respawn(self.svc, row, ev, {}, self.rt.api, fake_spawn, _binding, _execution)
        self.assertEqual(self.rt.instances[new_id]['state'], 'idle')
        self.assertEqual(self.rt.instances['job_1']['state'], 'stopped')
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            final_row = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (row['id'],)).fetchone())
            self.assertEqual(final_row['status'], 'accepted')

    async def test_deleted_and_superseded_and_explicit_stop_deliveries_do_not_spin_forever(self):
        _seed_identity(self.svc['root'], 'alice', 'exec_alice_1', state='deleted')
        self.rt.events.append({'seq': 1, 'owner': 'exec_alice_1', 'kind': 'context.exhausted', 'at': 10.0, 'data': {}})
        # Manually insert exhaustion delivery for deleted identity
        with dbs.transaction(self.svc['root']) as db:
            dbs.put(db, 'subscriptions', 'exhaustion.alice', {
                'id': 'exhaustion.alice', 'stream': 'agent.lifecycle', 'type': 'context.exhausted',
                'target': 'alice', 'equals': {'payload.identity': 'alice', 'payload.kind': 'persistent'},
                'action': 'respawn',
            })
        await lifecycle.poll(self.svc, self.rt.api, svc_mod.publish_tx)
        row = self._pending_deliveries()[0]
        ev = self._event(row['event'])
        await lifecycle.respawn(self.svc, row, ev, {}, self.rt.api, None, _binding, _execution)
        self.assertEqual(self._pending_deliveries(), [])
        self.assertEqual(self._all_deliveries()[0]['status'], 'cancelled')

        # Active identity with explicit user stop (not exhausted)
        _seed_identity(self.svc['root'], 'bob', 'exec_bob_1', state='active')
        self.rt.instances['exec_bob_1'] = {'id': 'exec_bob_1', 'state': 'stopped', 'exhausted': False, 'backend': 'local'}
        self.rt.events.append({'seq': 2, 'owner': 'exec_bob_1', 'kind': 'context.exhausted', 'at': 11.0, 'data': {}})
        await lifecycle.poll(self.svc, self.rt.api, svc_mod.publish_tx)
        row2 = self._pending_deliveries()[0]
        ev2 = self._event(row2['event'])
        await lifecycle.respawn(self.svc, row2, ev2, {}, self.rt.api, None, _binding, _execution)
        self.assertEqual(self._pending_deliveries(), [])
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            d2 = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (row2['id'],)).fetchone())
        self.assertEqual(d2['status'], 'cancelled')
        self.assertIn('stopped without exhaustion', d2['error'])

    async def test_private_identity_preserves_native_transcript_privacy(self):
        _seed_identity(
            self.svc['root'], 'personal', 'exec_priv_1',
            privacy={'diagnostics': False, 'completed_turns': 'discard'},
        )
        self.rt.instances['exec_priv_1'] = {'id': 'exec_priv_1', 'state': 'exhausted', 'exhausted': True, 'backend': 'local'}
        self.rt.events.append({'seq': 1, 'owner': 'exec_priv_1', 'kind': 'context.exhausted', 'at': 10.0, 'data': {}})
        await lifecycle.poll(self.svc, self.rt.api, svc_mod.publish_tx)
        row = self._pending_deliveries()[0]
        ev = self._event(row['event'])

        await lifecycle.respawn(self.svc, row, ev, {}, self.rt.api, None, _binding, _execution)
        # Must NOT have fetched /transcript or written previous/*.json to disk
        self.assertFalse(any(a.endswith('/transcript') for a, _ in self.rt.calls))
        prev_dir = self.svc['root'] / 'identities' / 'personal' / 'previous'
        self.assertFalse(prev_dir.exists())
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            prev = dbs.require(db, 'previous_transcripts', 'exec_priv_1')
        self.assertTrue(prev['native'])
        self.assertIsNone(prev['path'])


if __name__ == '__main__':
    unittest.main()
