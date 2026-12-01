"""Generated delivery/tick automatic recovery and handoff convergence tests.

Uses isolated SQLite state and scripted in-memory/HTTP runtime stubs (no GPU, no live state,
no external knowledge-tree CLI required).
"""
import asyncio
import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp import web

from cointos import context as event_context, job_lifecycle, knowledge, lifecycle, service, storage as dbs
from cointos_scheduler import execution_status, lifecycle_push, store as runtime_store
from tests.cointos.test_events import start


def _commit_rt_event(root, owner, kind, data):
    db = sqlite3.connect(Path(root) / 'state.sqlite3', timeout=30)
    try:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=FULL')
        db.execute('BEGIN IMMEDIATE')
        seq = runtime_store.emit(db, owner, kind, data)
        db.commit()
        return seq
    finally:
        db.close()


class ScriptedRuntime:
    """In-memory scripted runtime with fault injection for lost acks, cancellation, and state changes."""

    def __init__(self):
        self.backends = {'fixture': {'location': 'local'}}
        self.capabilities = {
            'context_versions': [1],
            'execution_protocol': 2,
            'input_modes': ['inject', 'queue'],
            'execution_status_versions': [1],
            'control_protocol': 1,
            'lifecycle_push_versions': [1],
        }
        self.instances = {}
        self.requests = {}
        self.outputs = {}
        self.calls = []
        self.revision = 1
        self.fail_inputs_once = {}
        self.fail_after_accept = set()
        self.cancel_on_input = set()
        self.fail_status_once = set()
        self.fail_events_list = False
        self.offline = False

    def add_instance(self, ident, state='idle', backend='fixture', exhausted=False):
        self.instances[ident] = {
            'id': ident,
            'backend': backend,
            'state': state,
            'exhausted': exhausted,
            'compaction': True,
        }
        self.requests.setdefault(ident, {})

    async def __call__(self, state, path, body=None):
        self.calls.append((path, body))
        if self.offline:
            raise ConnectionError('runtime offline')
        if path == 'backends':
            return dict(self.backends)
        if path == 'capabilities':
            return dict(self.capabilities)
        if path.startswith('events?'):
            if self.fail_events_list:
                raise ConnectionError('runtime events poll failed')
            return []
        if path == 'instances' and body is not None:
            ident = body['id']
            self.instances.setdefault(ident, {
                'id': ident,
                'backend': body['backend'],
                'state': 'idle',
                'exhausted': False,
                'compaction': body.get('compaction', True),
            })
            self.requests.setdefault(ident, {})
            return dict(self.instances[ident])
        parts = path.split('/')
        if len(parts) == 2 and parts[0] == 'instances':
            ident = parts[1]
            if ident not in self.instances:
                raise ValueError('HTTP 404: missing instance ' + ident)
            return dict(self.instances[ident])
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'status':
            ident = parts[1]
            if ident in self.fail_status_once:
                self.fail_status_once.remove(ident)
                raise ConnectionError('transient status failure')
            if ident not in self.instances:
                raise ValueError('HTTP 404: missing instance ' + ident)
            inst = self.instances[ident]
            reqs = list(self.requests.get(ident, {}).values())
            self.revision += 1
            return {
                'instance': dict(inst),
                'requests': [dict(r) for r in reqs],
                'revision': self.revision,
                'phase': execution_status.derive_phase(inst, reqs),
            }
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'inputs':
            ident = parts[1]
            if ident in self.cancel_on_input:
                self.cancel_on_input.remove(ident)
                raise asyncio.CancelledError()
            if ident in self.fail_inputs_once:
                err = self.fail_inputs_once.pop(ident)
                raise err
            inst = self.instances[ident]
            if inst['state'] in ('exhausted', 'complete', 'stopped', 'deleted'):
                raise ValueError('HTTP 409: instance not accepting inputs in state ' + inst['state'])
            reqs = self.requests.setdefault(ident, {})
            reqs.setdefault(body['id'], {**body, 'state': 'queued'})
            if ident in self.fail_after_accept:
                self.fail_after_accept.remove(ident)
                raise ConnectionError('lost ack after durable runtime accept')
            return dict(reqs[body['id']])
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'requests':
            return list(self.requests.get(parts[1], {}).values())
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'transcript':
            return {'instance': parts[1], 'messages': []}
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'events':
            return list(self.outputs.get(parts[1], []))
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'control':
            ident = parts[1]
            inst = self.instances[ident]
            action = body['action']
            inst['state'] = {'stop': 'stopped', 'resume': 'idle', 'pause': 'paused', 'delete': 'deleted'}[action]
            self.revision += 1
            return {'status': {
                'instance': dict(inst),
                'requests': list(self.requests.get(ident, {}).values()),
                'revision': self.revision,
                'phase': inst['state'],
            }}
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'binding':
            ident = parts[1]
            self.instances[ident]['backend'] = body['backend']
            return dict(self.instances[ident])
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] in ('stop', 'pause', 'resume'):
            ident = parts[1]
            self.instances[ident]['state'] = {'stop': 'stopped', 'pause': 'paused', 'resume': 'idle'}[parts[2]]
            return dict(self.instances[ident])
        raise AssertionError('unexpected scripted runtime path: ' + path)


def _seed_identity(state, ident, *, state_val='active', instance=None, station='desk', backend='fixture'):
    folder = state['root'] / 'identities' / ident
    private = folder / '.knowledge'
    (private / 'where' / 'am').mkdir(parents=True, exist_ok=True)
    (private / 'where' / 'am' / 'i.md').write_text(ident + '\n')
    event_context.atomic(folder / 'agent.json', json.dumps({'id': ident, 'station': station, 'backend': backend, 'context': ident}))
    inst = instance or service.execution(state, 'identity:' + ident)
    record = {
        'id': ident,
        'definition': {'id': ident, 'station': station, 'backend': backend, 'context': ident},
        'instance': inst,
        'station': station,
        'backend': backend,
        'backend_location': 'local',
        'local_only': False,
        'bootstrap_context': ident,
        'private_tree': str(private),
        'publish': ['*'],
        'state': state_val,
        'compaction': True,
    }
    with dbs.transaction(state['root']) as db:
        dbs.put(db, 'identities', ident, record)
        dbs.put(db, 'actors', inst, {'execution': inst, 'identity': ident, 'ephemeral': False})
        dbs.put(db, 'subscriptions', 'messages.' + ident, {
            'id': 'messages.' + ident, 'stream': 'agent.messages',
            'type': 'message.sent', 'target': ident, 'equals': {'payload.to': ident},
        })
    return record


class DeliveryTickRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='generated-delivery-recovery-')
        self.addCleanup(self.tmp.cleanup)
        self.root = dbs.initialize(Path(self.tmp.name) / 'events')
        self.work = Path(self.tmp.name) / 'work'
        self.work.mkdir()
        self.global_tree = Path(self.tmp.name) / 'global' / '.knowledge'
        self.global_tree.mkdir(parents=True)
        self.state = {
            'root': self.root,
            'url': 'http://generated.invalid',
            'token': 'generated-token',
            'config': {'poll_seconds': 0.1, 'global_tree': str(self.global_tree)},
            'delivery_lock': asyncio.Lock(),
            'source_locks': {},
            'source_tasks': {},
            'closing': False,
        }
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': str(self.work), 'tools': [], 'knowledge': False})
            dbs.put(db, 'streams', 'agent.messages', {'id': 'agent.messages', 'delivery_mode': 'inject', 'recipient_field': 'payload.to'})
            dbs.put(db, 'streams', 'agent.jobs', {'id': 'agent.jobs'})
            dbs.put(db, 'streams', 'agent.lifecycle', {'id': 'agent.lifecycle'})
            dbs.put(db, 'streams', 'work', {'id': 'work'})
        self.rt = ScriptedRuntime()
        self.rt_patch = patch.object(service, 'runtime', self.rt)
        self.rt_patch.start()
        self.addCleanup(self.rt_patch.stop)
        self.kb_boot_patch = patch.object(knowledge, 'bootstrap', lambda d, c='', g=None: (Path(d) / '.knowledge').mkdir(parents=True, exist_ok=True))
        self.kb_start_patch = patch.object(knowledge, 'startup', lambda d, v, g=None: 'generated-instructions')
        self.kb_boot_patch.start(); self.kb_start_patch.start()
        self.addCleanup(self.kb_boot_patch.stop); self.addCleanup(self.kb_start_patch.stop)

    def _deliveries(self):
        with contextlib.closing(dbs.connect(self.root)) as db:
            return [dict(r) for r in db.execute('SELECT * FROM deliveries ORDER BY rowid')]

    def _get(self, kind, key):
        with contextlib.closing(dbs.connect(self.root)) as db:
            return dbs.get(db, kind, key)

    async def test_reconcile_creating_reconfiguring_and_stale_identities_delivers_queued_events(self):
        # 1) Identity stuck in 'creating' after lost ack (instance already exists in runtime)
        id_creating_exists = _seed_identity(self.state, 'alice', state_val='creating')
        self.rt.add_instance(id_creating_exists['instance'], state='idle')

        # 2) Identity stuck in 'creating' before instance was created in runtime
        id_creating_new = _seed_identity(self.state, 'bob', state_val='creating')

        # 3) Identity stuck in 'reconfiguring' with applying backend_changes record
        id_reconf = _seed_identity(self.state, 'carol', state_val='reconfiguring')
        self.rt.add_instance(id_reconf['instance'], state='stopped')
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'backend_changes', 'chg-1', {
                'id': 'chg-1', 'identity': 'carol', 'instance': id_reconf['instance'],
                'backend': 'fixture', 'station': 'desk', 'previous': 'fixture', 'state': 'applying',
            })

        # 4) Identity with arbitrary stale non-hold state while runtime is idle
        id_stale = _seed_identity(self.state, 'dave', state_val='stale_internal_status')
        self.rt.add_instance(id_stale['instance'], state='idle')

        for target in ('alice', 'bob', 'carol', 'dave'):
            service.publish(self.state, {
                'stream': 'agent.messages', 'type': 'message.sent',
                'payload': {'to': target, 'text': 'hello ' + target}, 'id': 'msg-' + target,
            })

        await service.tick(self.state, poll=False, reconcile_runtime=False)

        for target in ('alice', 'bob', 'carol'):
            self.assertEqual(self._get('identities', target)['state'], 'active', target)
        self.assertEqual(self._get('backend_changes', 'chg-1')['state'], 'applied')
        deliveries = self._deliveries()
        self.assertEqual(len(deliveries), 4)
        self.assertEqual(sum(d['status']=='accepted' for d in deliveries),3)
        self.assertEqual(self._get('identities','dave')['state'],'stale_internal_status')
        for ident_rec in (id_creating_exists, id_creating_new, id_reconf):
            self.assertEqual(len(self.rt.requests[ident_rec['instance']]), 1)

    async def test_explicit_user_holds_paused_stopped_deleted_are_preserved(self):
        for hold in ('paused', 'stopped', 'deleted'):
            rec = _seed_identity(self.state, 'u_' + hold, state_val=hold)
            self.rt.add_instance(rec['instance'], state=hold)
            service.publish(self.state, {
                'stream': 'agent.messages', 'type': 'message.sent',
                'payload': {'to': 'u_' + hold, 'text': 'hold me'}, 'id': 'msg-' + hold,
            })

        await service.tick(self.state, poll=False, reconcile_runtime=False)

        for hold in ('paused', 'stopped', 'deleted'):
            self.assertEqual(self._get('identities', 'u_' + hold)['state'], hold)
        deliveries = self._deliveries()
        self.assertEqual(len(deliveries), 3)
        self.assertTrue(all(d['status'] == 'pending' and d['error'] for d in deliveries), deliveries)
        self.assertTrue(all(len(reqs) == 0 for reqs in self.rt.requests.values()))

    async def test_lost_ack_reconciles_original_execution_after_identity_replacement(self):
        parent=_seed_identity(self.state,'parent',state_val='active')
        original=parent['instance']
        self.rt.add_instance(original)
        service.publish(self.state,{'stream':'agent.messages','type':'message.sent',
            'payload':{'to':'parent','text':'one message'},'id':'replacement-ack'})
        self.rt.fail_after_accept.add(original)
        await service.tick(self.state,poll=False,reconcile_runtime=False)
        self.assertEqual(self._deliveries()[0]['status'],'pending')
        replacement='replacement-execution'
        self.rt.add_instance(replacement)
        with dbs.transaction(self.root) as db:
            owner=dbs.require(db,'identities','parent');owner['instance']=replacement
            dbs.put(db,'identities','parent',owner)
        await service.tick(self.state,poll=False,reconcile_runtime=False)
        self.assertEqual(self._deliveries()[0]['status'],'accepted')
        self.assertEqual(len(self.rt.requests[original]),1)
        self.assertEqual(len(self.rt.requests[replacement]),0)
        self.assertNotIn('_recipient',next(iter(self.rt.requests[original].values())))

    async def test_lost_ack_reconciles_from_canonical_runtime_state_even_after_target_completes(self):
        parent = _seed_identity(self.state, 'parent', state_val='active')
        self.rt.add_instance(parent['instance'], state='idle')

        # Persistent identity: runtime accepts input, ack is lost, then instance becomes exhausted before retry.
        service.publish(self.state, {
            'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'parent', 'text': 'lost ack msg'}, 'id': 'msg-lost-ack',
        })
        self.rt.fail_after_accept.add(parent['instance'])
        await service.tick(self.state, poll=False, reconcile_runtime=False)

        first = self._deliveries()[0]
        self.assertEqual(first['status'], 'pending')
        self.assertIsNotNone(first['request'])
        self.assertEqual(len(self.rt.requests[parent['instance']]), 1)

        # Instance becomes exhausted before retry (re-POSTing /inputs would 409!).
        self.rt.instances[parent['instance']]['state'] = 'exhausted'
        self.rt.instances[parent['instance']]['exhausted'] = True

        await service.tick(self.state, poll=False, reconcile_runtime=False)
        after = self._deliveries()[0]
        self.assertEqual(after['status'], 'accepted')
        self.assertIsNone(after['error'])
        self.assertEqual(len(self.rt.requests[parent['instance']]), 1)

        # Ephemeral job: runtime accepts input, ack is lost, then job completes before retry.
        job_id = 'job_ephemeral_1'
        job_folder = self.root / 'ephemera' / job_id
        job_folder.mkdir(parents=True, exist_ok=True)
        event_context.atomic(job_folder / 'agent.json', json.dumps({'id': job_id, 'context': 'job'}))
        self.rt.add_instance(job_id, state='idle')
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', job_id, {
                'id': job_id, 'origin': job_id, 'parent': 'parent', 'request': 'job_req_1',
                'station': 'desk', 'backend': 'fixture', 'compaction': True, 'admission': 'accepted',
            })
            dbs.put(db, 'subscriptions', 'job_msg', {
                'id': 'job_msg', 'stream': 'work', 'target': 'parent', 'execution': job_id,
            })
        service.publish(self.state, {'stream': 'work', 'type': 'ping', 'payload': {'x': 1}, 'id': 'eph-lost-ack'})
        self.rt.fail_after_accept.add(job_id)
        await service.tick(self.state, poll=False, reconcile_runtime=False)

        job_deliv = [d for d in self._deliveries() if d['subscription'] == 'job_msg'][0]
        self.assertEqual(job_deliv['status'], 'pending')

        # Job completes before retry: must reconcile to 'accepted', NOT 'undeliverable'!
        self.rt.instances[job_id]['state'] = 'complete'
        await service.tick(self.state, poll=False, reconcile_runtime=False)
        job_deliv_after = [d for d in self._deliveries() if d['subscription'] == 'job_msg'][0]
        self.assertEqual(job_deliv_after['status'], 'accepted')

    async def test_cancelled_admission_and_stranded_admitting_recover_without_restart(self):
        alice = _seed_identity(self.state, 'alice', state_val='active')
        self.rt.add_instance(alice['instance'], state='idle')
        service.publish(self.state, {
            'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'alice', 'text': 'cancel me'}, 'id': 'msg-cancel',
        })

        # Simulate asyncio.CancelledError (BaseException) mid-inputs admission.
        self.rt.cancel_on_input.add(alice['instance'])
        with self.assertRaises(asyncio.CancelledError):
            await service.tick(self.state, poll=False, reconcile_runtime=False)

        row = self._deliveries()[0]
        self.assertEqual(row['status'], 'pending')
        self.assertIsNotNone(row['request'])

        # Also simulate a delivery forcibly stranded in 'admitting' in SQLite.
        with dbs.transaction(self.root) as db:
            db.execute("UPDATE deliveries SET status='admitting' WHERE id=?", (row['id'],))

        # Next tick recovers 'admitting' -> 'pending' and delivers with the same request ID.
        await service.tick(self.state, poll=False, reconcile_runtime=False)
        after = self._deliveries()[0]
        self.assertEqual(after['status'], 'accepted')
        self.assertEqual(len(self.rt.requests[alice['instance']]), 1)

    async def test_exhausted_ephemeral_waits_for_respawn_and_follows_successor(self):
        parent = _seed_identity(self.state, 'parent', state_val='active')
        self.rt.add_instance(parent['instance'], state='idle')

        old_job = 'job_old'
        new_job = 'job_new'
        job_folder = self.root / 'ephemera' / old_job
        job_folder.mkdir(parents=True, exist_ok=True)
        event_context.atomic(job_folder / 'agent.json', json.dumps({'id': old_job, 'context': 'job'}))
        self.rt.add_instance(old_job, state='exhausted', exhausted=True)
        self.rt.add_instance(new_job, state='idle')

        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', old_job, {
                'id': old_job, 'origin': old_job, 'parent': 'parent', 'request': 'req_old',
                'station': 'desk', 'backend': 'fixture', 'compaction': True, 'admission': 'accepted',
            })
            dbs.put(db, 'subscriptions', 'exhaustion.' + old_job, {
                'id': 'exhaustion.' + old_job, 'stream': 'agent.lifecycle',
                'type': 'context.exhausted', 'target': 'parent', 'action': 'respawn',
                'equals': {'payload.execution': old_job}, 'enabled': True,
            })
            dbs.put(db, 'subscriptions', 'sub_job', {
                'id': 'sub_job', 'stream': 'work', 'target': 'parent', 'execution': old_job,
            })

        service.publish(self.state, {'stream': 'work', 'type': 'note', 'payload': {'m': 'keep'}, 'id': 'evt-eph-1'})
        await service.tick(self.state, poll=False, reconcile_runtime=False)

        # Must remain pending (NOT undeliverable!) while exhaustion respawn is enabled.
        row = self._deliveries()[0]
        self.assertEqual(row['status'], 'pending')
        self.assertIn('waiting for replacement', row['error'])

        # Respawn completes and links successor (even if subscription['execution'] still points at old_job).
        with dbs.transaction(self.root) as db:
            old_rec = dbs.require(db, 'ephemera', old_job)
            old_rec['successor'] = new_job
            dbs.put(db, 'ephemera', old_job, old_rec)
            dbs.put(db, 'ephemera', new_job, {
                'id': new_job, 'origin': old_job, 'parent': 'parent', 'request': 'req_new',
                'station': 'desk', 'backend': 'fixture', 'compaction': True, 'admission': 'accepted',
            })

        await service.tick(self.state, poll=False, reconcile_runtime=False)
        after = self._deliveries()[0]
        self.assertEqual(after['status'], 'accepted')
        self.assertEqual(len(self.rt.requests[new_job]), 1)
        self.assertEqual(len(self.rt.requests[old_job]), 0)

    async def test_respawn_runs_before_earlier_queued_message_in_same_tick(self):
        alice = _seed_identity(self.state, 'alice', state_val='active')
        old_inst = alice['instance']
        self.rt.add_instance(old_inst, state='exhausted', exhausted=True)
        with dbs.transaction(self.root) as db:
            lifecycle.ensure_subscriptions(db)

        # User message published FIRST (earlier rowid).
        service.publish(self.state, {
            'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'alice', 'text': 'deliver after respawn'}, 'id': 'msg-before-respawn',
        })
        # Exhaustion lifecycle event published SECOND (later rowid).
        service.publish(self.state, {
            'stream': 'agent.lifecycle', 'type': 'context.exhausted',
            'payload': {'identity': 'alice', 'execution': old_inst, 'kind': 'persistent', 'runtime_revision': 2},
            'id': 'exhaust-1',
        }, publisher='runtime')

        await service.tick(self.state, poll=False, reconcile_runtime=False)

        updated_alice = self._get('identities', 'alice')
        self.assertNotEqual(updated_alice['instance'], old_inst)
        deliveries = self._deliveries()
        self.assertEqual(len(deliveries), 2)
        self.assertTrue(all(d['status'] == 'accepted' for d in deliveries), deliveries)
        # New instance received both respawn continuation and the queued user message in the same tick.
        new_reqs = self.rt.requests[updated_alice['instance']]
        self.assertTrue(any('deliver after respawn' in r.get('text', '') for r in new_reqs.values()))

    async def test_deleted_subscription_and_lifecycle_poll_error_do_not_strand_work(self):
        alice = _seed_identity(self.state, 'alice', state_val='active')
        self.rt.add_instance(alice['instance'], state='idle')

        with dbs.transaction(self.root) as db:
            dbs.put(db, 'subscriptions', 'temp_sub', {'id': 'temp_sub', 'stream': 'work', 'target': 'alice'})
        service.publish(self.state, {'stream': 'work', 'type': 'a', 'payload': {}, 'id': 'evt-orphan'})
        service.publish(self.state, {
            'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'alice', 'text': 'still deliver'}, 'id': 'evt-good',
        })
        # Delete subscription directly while delivery is pending.
        with dbs.transaction(self.root) as db:
            db.execute("DELETE FROM objects WHERE kind='subscriptions' AND id='temp_sub'")

        # Also fail lifecycle.poll() transiently; unrelated deliveries must still succeed!
        self.rt.fail_events_list = True
        await service.tick(self.state, poll=False, reconcile_runtime=True)

        by_sub = {d['subscription']: d for d in self._deliveries()}
        self.assertEqual(by_sub['temp_sub']['status'], 'cancelled')
        self.assertEqual(by_sub['messages.alice']['status'], 'accepted')
        self.assertFalse(self._get('service_status', 'runtime_poll')['ok'])

    async def test_paced_backoff_avoids_busy_loop_without_retry_limit(self):
        alice = _seed_identity(self.state, 'alice', state_val='active')
        self.rt.add_instance(alice['instance'], state='idle')
        service.publish(self.state, {
            'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'alice', 'text': 'backoff test'}, 'id': 'evt-backoff',
        })

        self.rt.offline = True
        await service.tick(self.state, poll=False, reconcile_runtime=False, respect_backoff=True)
        calls_after_first = len(self.rt.calls)
        self.assertEqual(self._deliveries()[0]['status'], 'pending')

        # Immediate second background tick with respect_backoff=True skips hammering runtime.
        await service.tick(self.state, poll=False, reconcile_runtime=False, respect_backoff=True)
        self.assertEqual(len(self.rt.calls), calls_after_first)

        # Explicit tick (respect_backoff=False) retries immediately once runtime recovers.
        self.rt.offline = False
        await service.tick(self.state, poll=False, reconcile_runtime=False, respect_backoff=False)
        self.assertEqual(self._deliveries()[0]['status'], 'accepted')

    async def test_creating_ephemeral_reconciled_in_tick(self):
        parent = _seed_identity(self.state, 'parent', state_val='active')
        self.rt.add_instance(parent['instance'], state='idle')
        job_id = 'job_interrupted_create'
        self.rt.add_instance(job_id, state='idle')
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', job_id, {
                'id': job_id, 'origin': job_id, 'parent': 'parent', 'request': 'req_create_1',
                'station': 'desk', 'backend': 'fixture', 'compaction': True, 'admission': 'creating',
                'options':{'backend':'fixture','priority':0,'weight':1,'station':{'id':'desk','directory':str(self.work),'tools':[],'knowledge':False}},
                'input': {'id': 'req_create_1', 'text': 'finish my spawn', 'mode': 'inject'},
            })

        await service.tick(self.state, poll=False, reconcile_runtime=False)
        self.assertEqual(self._get('ephemera', job_id)['admission'], 'accepted')
        request=self._get('ephemera',job_id)['request']
        self.assertIn(request,self.rt.requests[job_id])
        self.assertEqual(self.rt.requests[job_id][request]['text'],'finish my spawn')


class PushCursorAndStartupResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='generated-push-resilience-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.global_dir = self.work / 'global' / '.knowledge'
        self.global_dir.mkdir(parents=True)
        self.rt_root = runtime_store.initialize(self.root / 'runtime-state')
        self.rt_token = 'disposable-token'
        self.rt_token_file = self.root / 'rt-token'
        self.rt_token_file.write_text(self.rt_token)
        self.rt_service = {
            'root': self.rt_root,
            'token': self.rt_token,
            'config': {'poll_seconds': 999, 'heartbeat_seconds': 999},
            'closing': False,
        }
        self.instances = {}
        self.requests = {}
        self.outputs = {}
        self.revision = 0
        self.fail_status_count = {}
        self.rt_offline = False

        async def handle_runtime(request):
            if self.rt_offline:
                return web.Response(status=503, text='runtime starting')
            path = request.path.strip('/').split('/')
            if path == ['events'] and request.query.get('follow') == '1':
                return await lifecycle_push.stream_events(request, self.rt_service)
            body = await request.json() if request.can_read_body else None
            if path == ['capabilities']:
                return web.json_response({
                    'context_versions': [1],
                    'execution_protocol': 2,
                    'input_modes': ['inject', 'queue'],
                    'execution_status_versions': [1],
                    'control_protocol': 1,
                    'lifecycle_push_versions': [1],
                })
            if path == ['backends']:
                return web.json_response({'fixture': {'location': 'local'}})
            if path == ['instances'] and request.method == 'POST':
                self.instances.setdefault(body['id'], {**body, 'state': 'idle'})
                return web.json_response(self.instances[body['id']])
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'status':
                ident = path[1]
                if self.fail_status_count.get(ident, 0) > 0:
                    self.fail_status_count[ident] -= 1
                    return web.Response(status=503, text='transient status error')
                inst = self.instances[ident]
                reqs = list(self.requests.get(ident, {}).values())
                self.revision += 1
                return web.json_response({
                    'instance': inst,
                    'requests': reqs,
                    'revision': self.revision,
                    'phase': execution_status.derive_phase(inst, reqs),
                })
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'inputs':
                ident = path[1]
                reqs = self.requests.setdefault(ident, {})
                reqs.setdefault(body['id'], {**body, 'state': 'queued'})
                return web.json_response(reqs[body['id']])
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'events':
                return web.json_response(self.outputs.get(path[1], []))
            return web.json_response({'ok': True})

        async def rt_cleanup(app):
            self.rt_service['closing'] = True
            lifecycle_push.close_watcher(self.rt_service)

        rt_app = web.Application()
        rt_app.router.add_route('*', '/{tail:.*}', handle_runtime)
        rt_app.on_shutdown.append(rt_cleanup)
        self.rt_runner, self.rt_url = await start(rt_app)
        self.addAsyncCleanup(self.rt_runner.cleanup)
        self.kb_boot_patch = patch.object(knowledge, 'bootstrap', lambda d, c='', g=None: (Path(d) / '.knowledge').mkdir(parents=True, exist_ok=True))
        self.kb_start_patch = patch.object(knowledge, 'startup', lambda d, v, g=None: 'generated-instructions')
        self.kb_boot_patch.start(); self.kb_start_patch.start()
        self.addCleanup(self.kb_boot_patch.stop); self.addCleanup(self.kb_start_patch.stop)

    async def test_push_loop_does_not_commit_cursor_on_failed_job_observation_and_recovers(self):
        events_app = service.application(
            self.root / 'events-push',
            {
                'poll_seconds': 999, 'push_retry_seconds': 0.01,
                'scheduler_url': self.rt_url,
                'scheduler_token_file': str(self.rt_token_file),
                'global_tree': str(self.global_dir),
            },
            'http://placeholder',
        )
        runner, url = await start(events_app)
        self.addAsyncCleanup(runner.cleanup)
        state = events_app['service']
        state['url'] = url
        self.assertTrue(state['push_enabled'])

        with dbs.transaction(state['root']) as db:
            dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': str(self.work), 'tools': [], 'knowledge': False})
        parent = _seed_identity(state, 'parent', state_val='active')
        self.instances[parent['instance']] = {'id': parent['instance'], 'state': 'idle', 'backend': 'fixture'}

        job_id = 'job_push_fail_1'
        self.instances[job_id] = {'id': job_id, 'state': 'complete', 'backend': 'fixture'}
        self.requests[job_id] = {'req_1': {'id': 'req_1', 'state': 'complete'}}
        self.outputs[job_id] = [{'kind': 'output', 'data': {'output': {'type': 'session.result', 'messages': []}}}]
        with dbs.transaction(state['root']) as db:
            job = {
                'id': job_id, 'origin': job_id, 'parent': 'parent', 'request': 'req_1',
                'station': 'desk', 'backend': 'fixture', 'compaction': True, 'admission': 'accepted',
                'notify_parent': True,
            }
            dbs.put(db, 'ephemera', job_id, job)
            dbs.put(db, 'actors', job_id, {'execution': job_id, 'identity': 'parent', 'ephemeral': True})
            job_lifecycle.ensure(db, job)

        # Inject a transient status failure on the FIRST observation attempt.
        self.fail_status_count[job_id] = 1
        complete_seq = await asyncio.to_thread(_commit_rt_event, self.rt_root, job_id, 'instance.complete', {'id': job_id})

        # Even with poll_seconds=999, push_loop must NOT drop the event; it retries with paced backoff and delivers!
        sub_id = job_lifecycle.subscription_name({'id': job_id, 'origin': job_id})
        deadline = time.monotonic() + 3.0
        delivered = None
        while time.monotonic() < deadline:
            with contextlib.closing(dbs.connect(state['root'])) as db:
                rows = [
                    dict(r) for r in db.execute(
                        "SELECT d.* FROM deliveries d JOIN events e ON e.id=d.event "
                        "WHERE d.subscription=? AND d.status='accepted' AND e.type='ephemeral.complete'",
                        (sub_id,),
                    )
                ]
                cursor = dbs.get(db, 'runtime_cursors', 'push')
                obs_err = dbs.get(db, 'job_observation_errors', job_id)
            if rows and cursor and cursor['after'] >= complete_seq and obs_err is None:
                delivered = rows
                break
            await asyncio.sleep(0.02)

        self.assertIsNotNone(delivered, 'expected push_loop to replay and deliver completion after transient status error')
        self.assertEqual(self.fail_status_count[job_id], 0)
        self.assertEqual(len(self.requests.get(parent['instance'], {})), 1)

    async def test_startup_survives_offline_runtime_and_syncs_when_runtime_recovers(self):
        self.rt_offline = True
        events_app = service.application(
            self.root / 'events-boot',
            {
                'poll_seconds': 0.05,
                'scheduler_url': self.rt_url,
                'scheduler_token_file': str(self.rt_token_file),
                'global_tree': str(self.global_dir),
            },
            'http://placeholder',
        )
        runner, url = await start(events_app)
        self.addAsyncCleanup(runner.cleanup)
        state = events_app['service']
        state['url'] = url

        self.assertFalse(state['runtime_synced'])
        with contextlib.closing(dbs.connect(state['root'])) as db:
            sync_status = dbs.get(db, 'service_status', 'runtime_sync')
        self.assertFalse(sync_status['ok'])

        # Bring runtime online; background loop must automatically sync metadata and enable push.
        self.rt_offline = False
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if state.get('runtime_synced') and state.get('push_enabled') and state.get('push_task'):
                break
            await asyncio.sleep(0.02)

        self.assertTrue(state.get('runtime_synced'))
        self.assertTrue(state.get('push_enabled'))
        self.assertIsNotNone(state.get('push_task'))


if __name__ == '__main__':
    unittest.main()
