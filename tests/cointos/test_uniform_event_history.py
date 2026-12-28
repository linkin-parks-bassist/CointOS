"""Uniform delivered-event history across refreshes, respawns and exclusions."""
import json
import tempfile
import unittest
from cointos import context, context_control as control, disclosure, storage as dbs


class UniformEventHistoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = dbs.initialize(self.temp.name)
        self.svc = {'root': self.root, 'config': {}, 'url': 'http://generated'}
        self.identity = {
            'id': 'prof', 'instance': 'old', 'state': 'active',
            'station': 'work', 'backend': 'local', 'backend_location': 'local',
            'compaction': False, 'definition': {'id': 'prof'},
        }
        folder = self.root / 'identities' / 'prof'
        folder.mkdir(parents=True)
        startup = folder / '.knowledge' / 'where' / 'am' / 'i.md'
        startup.parent.mkdir(parents=True)
        startup.write_text('You are the generated fixture agent.\n')
        (folder / 'agent.json').write_text(json.dumps({
            'id': 'prof',
            'compaction': False,
            'context_reset_threshold': 0.65,
            'event_history': {'max_events': 50, 'trim_events': 20},
        }))
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'prof', self.identity)
            dbs.put(db, 'identities', 'other', {
                'id': 'other', 'instance': 'other_old', 'state': 'active',
                'station': 'work', 'backend': 'local', 'backend_location': 'local',
                'definition': {'id': 'other'},
            })
            dbs.put(db, 'actors', 'old', {'execution': 'old', 'identity': 'prof', 'ephemeral': False})
            dbs.put(db, 'stations', 'work', {'id': 'work', 'directory': self.temp.name})
            for sid in (
                'work.teams.messages', 'work.outlook.inbox', 'telegram.prof.history',
                'other.private', 'agent.messages', 'agent.lifecycle',
                'agent.lifecycle.event_child1', 'system.tools',
            ):
                dbs.put(db, 'streams', sid, {'id': sid})
            dbs.put(db, 'subscriptions', 'prof.work.teams.messages', {
                'id': 'prof.work.teams.messages', 'stream': 'work.teams.messages',
                'target': 'prof', 'delivery_mode': 'inject',
            })
            dbs.put(db, 'subscriptions', 'prof.work.outlook.inbox', {
                'id': 'prof.work.outlook.inbox', 'stream': 'work.outlook.inbox',
                'target': 'prof', 'delivery_mode': 'inject',
            })
            dbs.put(db, 'subscriptions', 'prof.lifecycle.child1', {
                'id': 'prof.lifecycle.child1', 'stream': 'agent.lifecycle.event_child1',
                'target': 'prof', 'delivery_mode': 'inject',
            })
            dbs.put(db, 'subscriptions', 'prof.system.tools', {
                'id': 'prof.system.tools', 'stream': 'system.tools',
                'target': 'prof', 'delivery_mode': 'inject',
            })
            dbs.put(db, 'subscriptions', 'exhaustion.prof', {
                'id': 'exhaustion.prof', 'stream': 'agent.lifecycle',
                'target': 'prof', 'action': 'respawn',
            })
            dbs.put(db, 'subscriptions', 'messages.child_1', {
                'id': 'messages.child_1', 'stream': 'agent.messages',
                'target': 'prof', 'execution': 'child_1',
            })
            dbs.put(db, 'subscriptions', 'other.private.sub', {
                'id': 'other.private.sub', 'stream': 'other.private',
                'target': 'other', 'delivery_mode': 'inject',
            })
        self.instances = {'old': {'id': 'old', 'state': 'idle'}}
        self.inputs = {}

    def _insert_event_and_delivery(self, db, eid, stream, kind, text, target, sub_id, *, allowed_providers=None, deliver=True):
        db.execute(
            'INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) '
            'VALUES(?,?,?,?,?,?,?,?,?)',
            (eid, stream, kind, dbs.canonical({'text': text}), 'system', 1000.0, None, None, None),
        )
        if allowed_providers is not None:
            dbs.put(db, 'event_labels', eid, {'allowed_providers': allowed_providers})
        if deliver:
            did = dbs.digest([sub_id, eid])
            db.execute(
                'INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)',
                (did, eid, target, sub_id, 'accepted', None, None),
            )

    def test_hosted_history_batches_labels_and_matches_individual_disclosure(self):
        with dbs.transaction(self.root) as db:
            ids = {f'item-{i}' for i in range(401)}
            for i, eid in enumerate(sorted(ids)):
                self._insert_event_and_delivery(
                    db, eid, 'agent.messages', 'message.sent', eid, 'prof', None,
                    allowed_providers=['local'] if i % 5 == 0 else ['openai'], deliver=False)
            events = [dbs.event(row) for row in db.execute('SELECT * FROM events ORDER BY seq')]
            statements = []
            db.set_trace_callback(statements.append)
            try:
                expected = [e for e in events if disclosure.readable(db, e, 'hosted', 'openai')]
                individual = len(statements)
                statements.clear()
                actual = context.history_events(db, {}, ids, 401, 'hosted', 'openai')
            finally:
                db.set_trace_callback(None)
            self.assertEqual(actual, expected)
            self.assertEqual(len(actual), 320)
            self.assertEqual(len(statements), 2)
            self.assertGreaterEqual(individual, len(ids))
            print(f'401 events: {individual} individual label reads vs {len(statements)} joined batches')

            # Reusing decisions across providers or treating absent labels as
            # unrestricted would expose records to the wrong recipient.
            dbs.put(db, 'streams', 'legacy', {'allowed_providers': ['local']})
            for eid, stream in [('private', 'legacy'), ('public', 'agent.messages')]:
                self._insert_event_and_delivery(
                    db, eid, stream, 'message.sent', eid, 'prof', None, deliver=False)
            setting = {'include': [{'stream_prefix': 'leg'}, {'stream': 'agent.messages'}]}
            other = context.history_events(db, setting, ids, 403, 'hosted', 'other')
            self.assertEqual([e['id'] for e in other], ['public'])

    async def api(self, svc, path, body=None):
        if path == 'instances':
            self.instances.setdefault(body['id'], {**body, 'state': 'idle'})
        elif path.endswith('/status'):
            ident = path.split('/')[1]
            if ident not in self.instances:
                raise ValueError('HTTP 404: not found')
            return {'instance': self.instances[ident], 'revision': 1,
                    'phase': self.instances[ident]['state'], 'requests': []}
        elif path.endswith('/inputs'):
            self.inputs.setdefault(path, {}).setdefault(body['id'], body)
        elif path.endswith('/stop'):
            self.instances[path.split('/')[1]]['state'] = 'stopped'
        return {}

    async def _run_refresh(self):
        receipt = control.request(self.svc, 'prof', 'old', 'Resume work after refresh.', 'handoff-repro')
        self.assertTrue(receipt['accepted'])
        result = await control.advance(
            self.svc, 'old', 'completion', self.api,
            lambda _s, st, *_a, **_kw: dict(st), lambda *_a: 'new',
        )
        self.assertEqual(result['action'], 'rolled_over')
        admitted = list(self.inputs['instances/new/inputs'].values())
        self.assertEqual(len(admitted), 1)
        return admitted[0]

    async def test_seven_teams_deliveries_survive_refresh_without_include_allowlist(self):
        """Reproduces the 9 Dec 2026 cointelprofessional incident (7 Teams deliveries + Outlook)."""
        with dbs.transaction(self.root) as db:
            for i in range(1, 8):
                self._insert_event_and_delivery(
                    db, f'evt_teams_{i}', 'work.teams.messages', 'teams.message.received',
                    f'Teams message {i}', 'prof', 'prof.work.teams.messages',
                )
            for i in range(1, 3):
                self._insert_event_and_delivery(
                    db, f'evt_outlook_{i}', 'work.outlook.inbox', 'email.received',
                    f'Outlook email {i}', 'prof', 'prof.work.outlook.inbox',
                )
            # Non-matching / non-model-facing deliveries that must NOT enter prof's history:
            self._insert_event_and_delivery(
                db, 'evt_other', 'other.private', 'note',
                'Other identity secret', 'other', 'other.private.sub',
            )
            self._insert_event_and_delivery(
                db, 'evt_child', 'agent.messages', 'message.sent',
                'Child-only message', 'prof', 'messages.child_1',
            )
            self._insert_event_and_delivery(
                db, 'evt_respawn', 'agent.lifecycle', 'context.exhausted',
                'Respawn trigger', 'prof', 'exhaustion.prof',
            )

        continuation = await self._run_refresh()
        history_text = '\n'.join(msg['content'] for msg in continuation['context']['history'])
        for i in range(1, 8):
            self.assertIn(f'Teams message {i}', history_text)
        for i in range(1, 3):
            self.assertIn(f'Outlook email {i}', history_text)
        self.assertNotIn('Other identity secret', history_text)
        self.assertNotIn('Child-only message', history_text)
        self.assertNotIn('Respawn trigger', history_text)

    async def test_legacy_partial_include_still_carries_all_delivered_streams_and_archives(self):
        agent_path = self.root / 'identities' / 'prof' / 'agent.json'
        cfg = json.loads(agent_path.read_text())
        # Legacy partial allowlist omitting work.teams.messages, plus non-delivered .history archive.
        cfg['event_history'] = {
            'max_events': 50,
            'trim_events': 20,
            'include': [{'stream': 'telegram.prof.history'}, {'stream': 'work.outlook.inbox'}],
        }
        agent_path.write_text(json.dumps(cfg))

        with dbs.transaction(self.root) as db:
            self._insert_event_and_delivery(
                db, 'evt_archive_1', 'telegram.prof.history', 'message',
                'Imported v1 archive message', 'prof', 'none', deliver=False,
            )
            for i in range(1, 8):
                self._insert_event_and_delivery(
                    db, f'evt_teams_{i}', 'work.teams.messages', 'teams.message.received',
                    f'Teams message {i}', 'prof', 'prof.work.teams.messages',
                )
            self._insert_event_and_delivery(
                db, 'evt_outlook_1', 'work.outlook.inbox', 'email.received',
                'Outlook email 1', 'prof', 'prof.work.outlook.inbox',
            )

        continuation = await self._run_refresh()
        history_text = '\n'.join(msg['content'] for msg in continuation['context']['history'])
        self.assertIn('Imported v1 archive message', history_text)
        self.assertIn('Outlook email 1', history_text)
        for i in range(1, 8):
            self.assertIn(f'Teams message {i}', history_text)

    async def test_exclude_stream_and_stream_prefix_and_equals(self):
        agent_path = self.root / 'identities' / 'prof' / 'agent.json'
        cfg = json.loads(agent_path.read_text())
        cfg['event_history'] = {
            'max_events': 50,
            'trim_events': 20,
            'exclude': [
                {'stream_prefix': 'agent.lifecycle.'},
                {'stream': 'system.tools'},
                {'stream': 'work.teams.messages', 'equals': {'type': 'teams.heartbeat'}},
            ],
        }
        agent_path.write_text(json.dumps(cfg))

        with dbs.transaction(self.root) as db:
            self._insert_event_and_delivery(
                db, 'evt_teams_real', 'work.teams.messages', 'teams.message.received',
                'Real Teams message', 'prof', 'prof.work.teams.messages',
            )
            self._insert_event_and_delivery(
                db, 'evt_teams_hb', 'work.teams.messages', 'teams.heartbeat',
                'Heartbeat ping', 'prof', 'prof.work.teams.messages',
            )
            self._insert_event_and_delivery(
                db, 'evt_lc_child', 'agent.lifecycle.event_child1', 'job.progress',
                'Child tick', 'prof', 'prof.lifecycle.child1',
            )
            self._insert_event_and_delivery(
                db, 'evt_tools', 'system.tools', 'tools.changed',
                'Tool bump', 'prof', 'prof.system.tools',
            )

        continuation = await self._run_refresh()
        history_text = '\n'.join(msg['content'] for msg in continuation['context']['history'])
        self.assertIn('Real Teams message', history_text)
        self.assertNotIn('Heartbeat ping', history_text)
        self.assertNotIn('Child tick', history_text)
        self.assertNotIn('Tool bump', history_text)

    async def test_refresh_filters_local_only_events_for_hosted_identity(self):
        with dbs.transaction(self.root) as db:
            hosted = dict(self.identity, backend='hosted_b', backend_location='hosted')
            dbs.put(db, 'identities', 'prof', hosted)
            self._insert_event_and_delivery(
                db, 'evt_public', 'work.teams.messages', 'teams.message.received',
                'Public Teams event', 'prof', 'prof.work.teams.messages',
            )
            self._insert_event_and_delivery(
                db, 'evt_local_secret', 'work.teams.messages', 'teams.message.received',
                'LOCAL_ONLY_SECRET_REFRESH', 'prof', 'prof.work.teams.messages',
                allowed_providers=['local'],
            )

        continuation = await self._run_refresh()
        history_text = '\n'.join(msg['content'] for msg in continuation['context']['history'])
        self.assertIn('Public Teams event', history_text)
        self.assertNotIn('LOCAL_ONLY_SECRET_REFRESH', history_text)

    def test_selected_without_include_defaults_to_uniform_minus_exclude_and_validates(self):
        events = [
            {'id': 'e1', 'seq': 1, 'stream': 'work.teams.messages', 'type': 'msg', 'payload': {}},
            {'id': 'e2', 'seq': 2, 'stream': 'agent.lifecycle.x', 'type': 'tick', 'payload': {}},
            {'id': 'e3', 'seq': 3, 'stream': 'work.outlook.inbox', 'type': 'mail', 'payload': {}},
        ]
        uniform = context.selected(events, {'max_events': 10, 'trim_events': 2})
        self.assertEqual([e['id'] for e in uniform], ['e1', 'e2', 'e3'])
        filtered = context.selected(events, {
            'max_events': 10, 'trim_events': 2,
            'exclude': [{'stream_prefix': 'agent.lifecycle.'}],
        })
        self.assertEqual([e['id'] for e in filtered], ['e1', 'e3'])
        for bad in (
            {'max_events': 5, 'trim_events': 2, 'exclude': 'not-a-list'},
            {'max_events': 5, 'trim_events': 2, 'exclude': [{}]},
            {'max_events': 5, 'trim_events': 2, 'exclude': [{'stream': 'a', 'stream_prefix': 'b'}]},
            {'max_events': 5, 'trim_events': 2, 'exclude': [{'stream_prefix': ''}]},
        ):
            with self.assertRaises(ValueError):
                context.policy(bad)


if __name__ == '__main__':
    unittest.main()
