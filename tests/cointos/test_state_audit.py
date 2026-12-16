"""Functional regression tests for second-pass audit findings."""
import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cointos import service, context, event_resources, lifecycle, parentage, retention, storage as dbs


def _init_db(root):
    dbs.initialize(root)


def _seed_identity(root, ident_id, instance, *, state='active', privacy=None, definition=None):
    defn = {'id': ident_id, **(definition or {})}
    if privacy is not None:
        defn['privacy'] = privacy
    with dbs.transaction(root) as db:
        dbs.put(db, 'stations', 'desk', {'id': 'desk', 'tools': ['*']})
        dbs.put(db, 'identities', ident_id, {
            'id': ident_id,
            'state': state,
            'instance': instance,
            'station': 'desk',
            'backend': 'local',
            'backend_location': 'local',
            'publish': ['*'],
            'definition': defn,
        })
        dbs.put(db, 'actors', instance, {'execution': instance, 'identity': ident_id, 'ephemeral': False})


def _insert_event(db, event_id, stream, event_type, payload, publisher, *, seq=None):
    if seq is None:
        row = db.execute('SELECT COALESCE(MAX(seq), 0) AS m FROM events').fetchone()
        seq = row['m'] + 1
    db.execute(
        'INSERT INTO events(id,seq,stream,type,payload,publisher,at,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)',
        (event_id, seq, stream, event_type, dbs.canonical(payload), publisher, 100.0 + seq, 'op:' + event_id, 'fp:' + event_id),
    )


class SecondPassAuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _init_db(self.root)
        self.svc = {'root': self.root, 'config': {'poll_seconds': 1}}

    def tearDown(self):
        self.tmp.cleanup()

    def test_ret01_prune_preserves_active_ephemeral_window_events(self):
        _seed_identity(self.root, 'priv', 'exec_priv', privacy={'diagnostics': False})
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'job_live', {'id': 'job_live', 'origin': 'job_live', 'parent': 'priv', 'state': 'running'})
            dbs.put(db, 'ephemera', 'job_del', {'id': 'job_del', 'origin': 'job_del', 'parent': 'priv', 'state': 'deleted'})
            _insert_event(db, 'ev_live', 'agent.messages', 'message.sent', {'to': 'job_live', 'text': 'keep me'}, 'priv')
            _insert_event(db, 'ev_del', 'agent.messages', 'message.sent', {'to': 'job_del', 'text': 'prune me'}, 'priv')
        context.atomic(self.root / 'identities' / 'priv' / 'context' / 'window.json', json.dumps({'version': 1, 'events': []}))
        context.atomic(self.root / 'ephemera' / 'job_live' / 'context' / 'window.json', json.dumps({'version': 1, 'events': ['ev_live']}))
        context.atomic(self.root / 'ephemera' / 'job_del' / 'context' / 'window.json', json.dumps({'version': 1, 'events': ['ev_del']}))

        res = retention.prune(self.svc, completed_requests=set())
        self.assertEqual(res['events_tombstoned'], 1)
        with contextlib.closing(dbs.connect(self.root)) as db:
            events = {e['id']: e['payload'] for e in dbs.events(db)}
        self.assertEqual(events['ev_live'], {'to': 'job_live', 'text': 'keep me'})
        self.assertEqual(events['ev_del'], retention.TOMBSTONE)

    def test_ret02_prune_fallback_window_reads_agent_json_policy(self):
        _seed_identity(self.root, 'priv', 'exec_priv', privacy={'diagnostics': False})
        agent_dir = self.root / 'identities' / 'priv'
        policy = {'max_events': 2, 'trim_events': 1, 'include': [{'stream': 'work', 'equals': {}}]}
        context.atomic(agent_dir / 'agent.json', json.dumps({'id': 'priv', 'event_history': policy}))
        with dbs.transaction(self.root) as db:
            _insert_event(db, 'ev1', 'work', 'item', {'text': 'old'}, 'priv', seq=1)
            _insert_event(db, 'ev2', 'work', 'item', {'text': 'new'}, 'priv', seq=2)

        res = retention.prune(self.svc, completed_requests=set())
        self.assertEqual(res['events_tombstoned'], 1)
        with contextlib.closing(dbs.connect(self.root)) as db:
            events = {e['id']: e['payload'] for e in dbs.events(db)}
        self.assertEqual(events['ev1'], retention.TOMBSTONE)
        self.assertEqual(events['ev2'], {'text': 'new'})

    def test_ret03_prune_scrubs_terminal_non_accepted_delivery_requests(self):
        _seed_identity(self.root, 'priv', 'exec_priv', privacy={'diagnostics': False})
        context.atomic(self.root / 'identities' / 'priv' / 'context' / 'window.json', json.dumps({'version': 1, 'events': []}))
        with dbs.transaction(self.root) as db:
            _insert_event(db, 'ev1', 'agent.messages', 'message.sent', {'to': 'priv', 'text': 'secret'}, 'priv')
            for idx, status in enumerate(('cancelled', 'undeliverable', 'not_met', 'pending')):
                db.execute(
                    'INSERT INTO deliveries(id,event,target,subscription,status,request,error) VALUES(?,?,?,?,?,?,?)',
                    (f'd{idx}', 'ev1', 'priv', 'sub1', status, json.dumps({'id': f'req_{idx}', 'text': 'secret'}), None),
                )

        res = retention.prune(self.svc, completed_requests=set())
        self.assertEqual(res['delivery_requests_scrubbed'], 3)
        with contextlib.closing(dbs.connect(self.root)) as db:
            rows = {r['id']: r['request'] for r in db.execute('SELECT id, request FROM deliveries')}
        self.assertIsNone(rows['d0'])
        self.assertIsNone(rows['d1'])
        self.assertIsNone(rows['d2'])
        self.assertIsNotNone(rows['d3'])

    def test_ret04_prune_does_not_scrub_inflight_respawn_input(self):
        _seed_identity(self.root, 'priv', 'exec_priv', privacy={'diagnostics': False})
        context.atomic(self.root / 'identities' / 'priv' / 'context' / 'window.json', json.dumps({'version': 1, 'events': []}))
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'respawns', 'r_bound', {'id': 'r_bound', 'execution': 'exec_priv', 'state': 'bound', 'input': {'id': 'in1', 'text': 'secret'}})
            dbs.put(db, 'respawns', 'r_acc', {'id': 'r_acc', 'execution': 'exec_priv', 'state': 'accepted', 'input': {'id': 'in2', 'text': 'secret'}})

        res = retention.prune(self.svc, completed_requests={'in1', 'in2'})
        self.assertEqual(res['delivery_requests_scrubbed'], 1)
        with contextlib.closing(dbs.connect(self.root)) as db:
            r_bound = dbs.require(db, 'respawns', 'r_bound')
            r_acc = dbs.require(db, 'respawns', 'r_acc')
        self.assertIn('input', r_bound)
        self.assertNotIn('input', r_acc)
        self.assertFalse(r_acc['input_retained'])


    def test_ret06_prune_scrubs_finished_private_owned_timer_without_subscriptions(self):
        _seed_identity(self.root, 'priv', 'exec_priv', privacy={'diagnostics': False})
        context.atomic(self.root / 'identities' / 'priv' / 'context' / 'window.json', json.dumps({'version': 1, 'events': []}))
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'sources', 't1', {'id': 't1', 'kind': 'timer', 'stream': 'priv.notes', 'owner': 'priv', 'at': 100.0, 'message': 'private reminder'})
            dbs.put(db, 'cursors', 't1', {'finished': True})

        res = retention.prune(self.svc, completed_requests=set())
        self.assertEqual(res['sources_scrubbed'], 1)
        with contextlib.closing(dbs.connect(self.root)) as db:
            src = dbs.require(db, 'sources', 't1')
        self.assertNotIn('message', src)

    def test_lif01_ensure_job_message_inbox_preserves_customizations_and_skips_deleted(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'j1', {'id': 'j1', 'origin': 'j1', 'parent': 'alice', 'successor': 'j2'})
            dbs.put(db, 'ephemera', 'j2', {'id': 'j2', 'origin': 'j1', 'parent': 'alice', 'state': 'running'})
            dbs.put(db, 'subscriptions', 'messages.j1', {
                'id': 'messages.j1', 'stream': 'agent.messages', 'type': 'message.sent',
                'target': 'alice', 'execution': 'j1', 'equals': {'payload.to': 'j1'},
                'revive_on_delivery': True, 'enabled': False, 'delivery_mode': 'queue',
            })
            updated = lifecycle.ensure_job_message_inbox(db, dbs.require(db, 'ephemera', 'j1'))
            self.assertEqual(updated['execution'], 'j2')
            self.assertEqual(updated['delivery_mode'], 'queue')
            self.assertFalse(updated['enabled'])

            dbs.put(db, 'ephemera', 'j_del', {'id': 'j_del', 'origin': 'j_del', 'parent': 'alice', 'state': 'deleted'})
            self.assertIsNone(lifecycle.ensure_job_message_inbox(db, dbs.require(db, 'ephemera', 'j_del')))
            self.assertIsNone(dbs.get(db, 'subscriptions', 'messages.j_del'))

    async def test_lif02_respawn_creating_receipt_detects_superseded_persistent_and_ephemeral(self):
        _seed_identity(self.root, 'alice', 'exec_rebound')
        calls = []

        async def api(service, path, body=None):
            calls.append((path, body))
            return {'state': 'stopped'}

        with dbs.transaction(self.root) as db:
            dbs.put(db, 'respawns', 'ev1', {'id': 'ev1', 'execution': 'exec_partial', 'previous': 'exec_old', 'state': 'creating'})
            db.execute(
                'INSERT INTO deliveries(id,event,target,subscription,status,request,error) VALUES(?,?,?,?,?,?,?)',
                ('d1', 'ev1', 'alice', 'exhaustion.alice', 'pending', None, None),
            )
        ev = {'id': 'ev1', 'publisher': 'runtime', 'type': 'context.exhausted', 'payload': {'execution': 'exec_old', 'kind': 'persistent'}}
        await lifecycle.respawn(self.svc, {'id': 'd1', 'target': 'alice'}, ev, {}, api, None, None, None)

        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(dbs.require(db, 'identities', 'alice')['instance'], 'exec_rebound')
            row = db.execute('SELECT status FROM deliveries WHERE id=?', ('d1',)).fetchone()
            self.assertEqual(row['status'], 'cancelled')
        self.assertIn(('instances/exec_partial/stop', {}), calls)

        # Ephemeral with creating receipt whose job already has another successor
        spawn_called = False
        async def fail_spawn(*args, **kwargs):
            nonlocal spawn_called
            spawn_called = True
            raise AssertionError('spawn should not be called')

        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'j_old', {'id': 'j_old', 'origin': 'j_old', 'parent': 'alice', 'successor': 'j_other'})
            dbs.put(db, 'respawns', 'ev2', {'id': 'ev2', 'execution': 'j_partial', 'previous': 'j_old', 'state': 'creating'})
            db.execute(
                'INSERT INTO deliveries(id,event,target,subscription,status,request,error) VALUES(?,?,?,?,?,?,?)',
                ('d2', 'ev2', 'alice', 'exhaustion.j_old', 'pending', None, None),
            )
        ev2 = {'id': 'ev2', 'publisher': 'runtime', 'type': 'context.exhausted', 'payload': {'execution': 'j_old', 'kind': 'ephemeral'}}
        await lifecycle.respawn(self.svc, {'id': 'd2', 'target': 'alice'}, ev2, {}, api, fail_spawn, None, None)
        self.assertFalse(spawn_called)
        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(db.execute('SELECT status FROM deliveries WHERE id=?', ('d2',)).fetchone()['status'], 'cancelled')

    async def test_missing_predecessor_keeps_replacement_retryable(self):
        _seed_identity(self.root, 'alice', 'exec_old')

        async def api(service, path, body=None):
            if path == 'instances/exec_old':
                raise ValueError('HTTP 404: instance not found')
            return {'state': 'stopped'}

        with dbs.transaction(self.root) as db:
            db.execute(
                'INSERT INTO deliveries(id,event,target,subscription,status,request,error) VALUES(?,?,?,?,?,?,?)',
                ('d1', 'ev404', 'alice', 'exhaustion.alice', 'pending', None, None),
            )
        ev = {'id': 'ev404', 'publisher': 'runtime', 'type': 'context.exhausted', 'payload': {'execution': 'exec_old', 'kind': 'persistent'}}
        with self.assertRaisesRegex(ValueError,'HTTP 404'):
            await lifecycle.respawn(self.svc, {'id': 'd1', 'target': 'alice'}, ev, {}, api, None, None, None)
        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(db.execute('SELECT status FROM deliveries WHERE id=?', ('d1',)).fetchone()['status'], 'pending')

    async def test_lif04_respawn_ephemeral_respects_private_identity_diagnostics_false(self):
        _seed_identity(self.root, 'priv', 'exec_priv', privacy={'diagnostics': False})
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'j1', {
                'id': 'j1', 'origin': 'j1', 'parent': 'priv', 'station': 'desk',
                'request': 'req1', 'input': {'id': 'req1', 'text': 'private task'}, 'options': {},
            })
            db.execute(
                'INSERT INTO deliveries(id,event,target,subscription,status,request,error) VALUES(?,?,?,?,?,?,?)',
                ('d1', 'ev_ep', 'priv', 'exhaustion.j1', 'pending', None, None),
            )
        calls = []
        async def api(service, path, body=None):
            calls.append(path)
            if path == 'instances/j1':
                return {'id': 'j1', 'state': 'exhausted', 'exhausted': True, 'backend': 'local', 'compaction': True}
            return {'state': 'stopped'}

        async def fake_spawn(service, identity, text, operation, **kwargs):
            with dbs.transaction(self.root) as db:
                dbs.put(db, 'ephemera', 'j2', {'id': 'j2', 'origin': 'j1', 'parent': 'priv', 'station': 'desk'})
            self.assertIn('private task', text)
            return {'id': 'j2'}

        ev = {'id': 'ev_ep', 'publisher': 'runtime', 'type': 'context.exhausted', 'payload': {'execution': 'j1', 'kind': 'ephemeral'}}
        await lifecycle.respawn(self.svc, {'id': 'd1', 'target': 'priv'}, ev, {}, api, fake_spawn, None, lambda s, k: 'j2')

        self.assertFalse(any(p.endswith('/transcript') or p.endswith('/requests') for p in calls))
        self.assertFalse((self.root / 'ephemera' / 'j1' / 'previous').exists())
        with contextlib.closing(dbs.connect(self.root)) as db:
            prev = dbs.require(db, 'previous_transcripts', 'j1')
        self.assertTrue(prev['native'])
        self.assertIsNone(prev['path'])

    def test_lif05_bind_job_successor_rejects_cycles_and_resolves_chain_tip(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'j0', {'id': 'j0', 'origin': 'j0', 'parent': 'alice'})
            dbs.put(db, 'ephemera', 'j1', {'id': 'j1', 'origin': 'j0', 'parent': 'alice'})
            dbs.put(db, 'ephemera', 'j2', {'id': 'j2', 'origin': 'j0', 'parent': 'alice'})
            dbs.put(db, 'subscriptions', 's0', {'id': 's0', 'execution': 'j0', 'stream': 'agent.messages', 'target': 'alice'})

            with self.assertRaisesRegex(ValueError, 'cyclic'):
                lifecycle.bind_job_successor(db, 'j1', 'j1')

            lifecycle.bind_job_successor(db, 'j1', 'j2')
            with self.assertRaisesRegex(ValueError, 'cyclic'):
                lifecycle.bind_job_successor(db, 'j2', 'j1')

            lifecycle.bind_job_successor(db, 'j0', 'j1')
            self.assertEqual(dbs.require(db, 'subscriptions', 's0')['execution'], 'j2')

    def test_par01_revived_parent_ephemeral_owns_child_and_resolves_parent_directory(self):
        _seed_identity(self.root, 'owner', 'exec_owner')
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'a1', {'id': 'a1', 'origin': 'a1', 'parent': 'owner', 'successor': 'a2'})
            dbs.put(db, 'ephemera', 'a2', {'id': 'a2', 'origin': 'a1', 'parent': 'owner'})
            dbs.put(db, 'ephemera', 's1', {'id': 's1', 'origin': 's1', 'parent': 'owner'})
            child = {'id': 'b1', 'origin': 'b1', 'parent': 'owner', 'parent_job': 'a2', 'ancestors': ['owner', 'a1']}
            dbs.put(db, 'ephemera', 'b1', child)

            self.assertTrue(parentage.owns({'identity': 'owner', 'execution': 'a2', 'ephemeral': True}, child, db))
            self.assertTrue(parentage.owns({'identity': 'owner', 'execution': 'a1', 'ephemeral': True}, child, db))
            self.assertFalse(parentage.owns({'identity': 'owner', 'execution': 's1', 'ephemeral': True}, child, db))
            owner = dbs.require(db, 'identities', 'owner')
            self.assertEqual(parentage.directory(self.root, child, owner), self.root / 'ephemera' / 'a1')


    def test_ctx01_register_and_configuration_handle_null_policy_fields_and_validate_continuation(self):
        folder = self.root / 'identities' / 'ctx_agent'
        with mock.patch('cointos.context.knowledge.bootstrap'), mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            context.register(folder, {
                'id': 'ctx_agent',
                'event_delivery': None,
                'stream_event_delivery': None,
                'compaction': None,
                'continuation_seconds': None,
                'instructions': None,
            })
            # Write explicit nulls on disk to verify configuration() strips them cleanly
            context.atomic(folder / 'agent.json', json.dumps({
                'id': 'ctx_agent',
                'continuation_seconds': None,
                'instructions': None,
            }))
            cfg, inst = context.configuration(folder)
            self.assertEqual(inst, 'inst')
            self.assertNotIn('continuation_seconds', cfg)
            self.assertNotIn('instructions', cfg)

            with self.assertRaisesRegex(ValueError, 'continuation_seconds'):
                context.register(self.root / 'identities' / 'bad_cont', {'id': 'bad_cont', 'continuation_seconds': -1})

            context.atomic(folder / 'agent.json', json.dumps({'id': 'ctx_agent', 'continuation_seconds': float('nan')}))
            with self.assertRaisesRegex(ValueError, 'continuation_seconds'):
                context.configuration(folder)

    def test_ctx02_packet_does_not_duplicate_current_on_seq_tie(self):
        folder = self.root / 'identities' / 'tie_agent'
        policy = {'max_events': 5, 'trim_events': 2, 'include': [{'stream': 's', 'equals': {}}]}
        defn = {'id': 'tie_agent', 'event_history': policy}
        ev_a = {'id': 'ev_cur', 'seq': 5, 'stream': 's', 'type': 't', 'publisher': 'p', 'at': 10.0, 'payload': {'text': 'current'}}
        ev_b = {'id': 'ev_other', 'seq': 5, 'stream': 's', 'type': 't', 'publisher': 'p', 'at': 11.0, 'payload': {'text': 'other'}}
        with mock.patch('cointos.context.knowledge.bootstrap'), mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            pkt = context.packet(folder, defn, [ev_a, ev_b], ev_a)
        window = json.loads((folder / 'context' / 'window.json').read_text())['events']
        self.assertEqual(window, ['ev_other', 'ev_cur'])
        self.assertEqual(len(pkt['context']['history']), 1)
        self.assertIn('ev_other', pkt['context']['history'][0]['content'])
        self.assertIn('ev_cur', pkt['text'])

    def test_packet_ignores_stale_grant_copy_but_rejects_real_binding_change(self):
        folder = self.root / 'identities' / 'grant_agent'
        folder.mkdir(parents=True)
        definition = {'id': 'grant_agent', 'station': 'desk', 'backend': 'local'}
        config = {**definition, 'startup_knowledge': ['where/am/i.md'], 'allowed_providers': ['local']}
        (folder / 'agent.json').write_text(json.dumps(config))
        ev = {'id': 'ev_grant', 'seq': 1, 'stream': 'agent.messages', 'type': 'message.sent',
              'publisher': 'desk', 'at': 1.0, 'payload': {'text': 'hi'}}
        with mock.patch('cointos.context.knowledge.bootstrap'), mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            pkt = context.packet(folder, definition, [ev], ev)
            self.assertIn('ev_grant', pkt['text'])
            (folder / 'agent.json').write_text(json.dumps({**config, 'station': 'other'}))
            with self.assertRaisesRegex(ValueError, 'binding changed on disk'):
                context.packet(folder, definition, [ev], ev)

    def test_packet_survives_spawn_stations_and_metadata_drift_without_locking_up(self):
        folder = self.root / 'identities' / 'spawn_agent'
        folder.mkdir(parents=True)
        definition = {'id': 'spawn_agent', 'station': 'desk', 'backend': 'local',
                      'spawn_stations': ['desk', 'project-a'], 'publish': ['*']}
        config = {'id': 'spawn_agent', 'station': 'desk', 'backend': 'local',
                  'spawn_stations': ['desk'], 'startup_knowledge': ['where/am/i.md']}
        (folder / 'agent.json').write_text(json.dumps(config))
        ev = {'id': 'ev_spawn', 'seq': 1, 'stream': 'agent.messages', 'type': 'message.sent',
              'publisher': 'desk', 'at': 1.0, 'payload': {'text': 'hi'}}
        with mock.patch('cointos.context.knowledge.bootstrap'), mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            pkt = context.packet(folder, definition, [ev], ev)
            self.assertIn('ev_spawn', pkt['text'])
            (folder / 'agent.json').write_text(json.dumps({**config, 'backend': 'other-backend'}))
            with self.assertRaisesRegex(ValueError, 'binding changed on disk'):
                context.packet(folder, definition, [ev], ev)

    def test_owned_stream_does_not_mutate_execution_binding(self):
        defn = {'id': 'alice', 'subscribe': ['agent.messages']}
        _seed_identity(self.root, 'alice', 'exec_alice', definition=defn)
        folder = self.root / 'identities' / 'alice'
        with mock.patch('cointos.context.knowledge.bootstrap'), mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            context.register(folder, defn)
            actor = {'identity': 'alice', 'execution': 'exec_alice', 'ephemeral': False}
            with contextlib.closing(dbs.connect(self.root)) as db:
                ident = dbs.require(db, 'identities', 'alice')
            event_resources.manage(self.svc, actor, ident, {}, 'create_stream', {'id': 'alice.work'})
            with contextlib.closing(dbs.connect(self.root)) as db:
                updated_ident = dbs.require(db, 'identities', 'alice')
            ev = {'id': 'ev1', 'seq': 1, 'stream': 'alice.work', 'type': 't', 'publisher': 'alice', 'at': 1.0, 'payload': {'text': 'hi'}}
            # Must NOT raise 'agent execution binding changed on disk'
            pkt = context.packet(folder, updated_ident['definition'], [ev], ev)
            self.assertIn('ev1', pkt['text'])
            self.assertEqual(updated_ident['definition']['subscribe'],['agent.messages'])
            self.assertTrue(service.event_subscriptions(self.svc,actor,{'streams':['alice.work']}))

    def test_res02_event_resources_missing_keys_and_remove_source_unknown_args(self):
        _seed_identity(self.root, 'alice', 'exec_alice')
        actor = {'identity': 'alice', 'execution': 'exec_alice', 'ephemeral': False}
        with contextlib.closing(dbs.connect(self.root)) as db:
            ident = dbs.require(db, 'identities', 'alice')
            dbs.put(db, 'streams', 's1', {'id': 's1', 'owner': 'alice'})
            dbs.put(db, 'sources', 'src1', {'id': 'src1', 'kind': 'startup', 'stream': 's1', 'owner': 'alice', 'enabled': True})

        with self.assertRaises(ValueError):
            event_resources.manage(self.svc, actor, ident, {}, 'create_stream', {})
        with self.assertRaises(ValueError):
            event_resources.manage(self.svc, actor, ident, {}, 'configure_source', {'id': 'src2', 'kind': 'startup'})
        with self.assertRaises(ValueError):
            event_resources.manage(self.svc, actor, ident, {}, 'configure_source', {'stream': 's1', 'kind': 'startup'})
        with self.assertRaises(ValueError):
            event_resources.manage(self.svc, actor, ident, {}, 'remove_source', {})


if __name__ == '__main__':
    unittest.main()
