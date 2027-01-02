"""Cross-trigger ownership and durable continuation, without production agents."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from cointos import context_control as control, service, storage as dbs


class ContextControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = dbs.initialize(self.temp.name)
        self.svc = {'root': self.root, 'config': {}, 'url': 'http://generated'}
        self.identity = {'id': 'coin', 'instance': 'old', 'state': 'active',
                         'station': 'desk', 'backend': 'local', 'compaction': False,
                         'definition': {'id': 'coin'}}
        folder = self.root / 'identities' / 'coin'
        folder.mkdir(parents=True)
        startup = folder / '.knowledge' / 'where' / 'am' / 'i.md'
        startup.parent.mkdir(parents=True)
        startup.write_text('You are the generated fixture agent.\n')
        (folder / 'agent.json').write_text(json.dumps({
            'id': 'coin', 'compaction': False, 'context_reset_threshold': .65}))
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'coin', self.identity)
            dbs.put(db, 'actors', 'old', {'execution': 'old', 'identity': 'coin', 'ephemeral': False})
            dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': self.temp.name})
        self.instances = {'old': {'id': 'old', 'state': 'idle'}}
        self.inputs = {}
        self.calls = []
        self.used = 90000
        self.busy = True
        self.requests = None
        self.fail = None

    def record(self):
        with dbs.connect(self.root) as db:
            return dbs.get(db, 'context_controls', 'coin')

    def backdate(self, seconds=3600):
        """Move the hold and its last measured progress into the past."""
        with dbs.transaction(self.root) as db:
            record = dbs.require(db, 'context_controls', 'coin')
            record['at'] = time.time() - seconds
            record['observed'] = {'tokens': int(record.get('used') or 0),
                                  'at': time.time() - seconds}
            dbs.put(db, 'context_controls', 'coin', record)

    def notice(self):
        return 'ctxrefresh_' + dbs.digest('old')[:24]

    def outstanding(self, ident):
        if ident != 'old':
            return []
        if self.requests is not None:
            return self.requests
        return [{'id': 'work', 'state': 'running'}] if self.busy else []

    async def api(self, svc, path, body=None):
        self.calls.append((path, body))
        if path == 'telemetry':
            return {'instances': {'old': {'prompt_tokens': self.used, 'active': self.busy}}}
        if path == 'backends':
            return {'local': {'context': 131072, 'output': 8192}}
        if path == 'instances':
            self.instances.setdefault(body['id'], {**body, 'state': 'idle'})
        elif path.endswith('/status'):
            ident = path.split('/')[1]
            if ident not in self.instances:
                raise ValueError('HTTP 404: not found')
            return {'instance': self.instances[ident], 'revision': 1,
                    'phase': 'running' if ident == 'old' and self.busy else self.instances[ident]['state'],
                    'requests': self.outstanding(ident)}
        elif path.endswith('/inputs'):
            self.inputs.setdefault(path, {}).setdefault(body['id'], body)
        elif path.endswith('/stop'):
            self.instances[path.split('/')[1]]['state'] = 'stopped'
            if getattr(self, 'pause_after_stop', False):
                self.instances['new']['state'] = 'paused'
        if path == self.fail:
            self.fail = None
            raise OSError('generated lost acknowledgement')
        return {}

    async def advance(self, owner='old', svc=None):
        return await control.advance(svc or self.svc, owner, 'completion', self.api,
                                     lambda _s, st, *_a, **_kw: dict(st), lambda *_a: 'new')

    async def test_guard_and_pressure_share_one_notice_across_restart_and_lower_usage(self):
        held = await control.assess(self.svc, self.identity, 'old', .65, self.api)
        await control.notify(self.svc, held, self.api)
        self.used = 16000  # A small auxiliary request cannot erase pressure.
        restarted = {'root': self.root, 'config': {}}
        await self.advance(svc=restarted)
        again = await control.assess(restarted, self.identity, 'old', .65, self.api)
        await control.notify(restarted, again, self.api)
        self.assertEqual(len([p for p, _ in self.calls if p.endswith('/inputs')]), 1)
        self.assertEqual(self.record()['state'], 'draining')
        self.assertEqual(self.record()['used'], 90000)

    async def test_held_control_refreshes_usage_without_reopening(self):
        held = await control.assess(self.svc, self.identity, 'old', .65, self.api)
        await control.notify(self.svc, held, self.api)
        self.used = 125000  # The save turn keeps growing under the committed hold.
        again = await control.assess(self.svc, self.identity, 'old', .65, self.api)
        self.assertEqual(again['state'], 'draining')
        self.assertEqual(self.record()['used'], 125000)
        self.assertAlmostEqual(self.record()['ratio'], 125000 / 131072)
        self.assertTrue(self.record()['near_ceiling'])
        await control.notify(self.svc, again, self.api)
        self.assertEqual(len([path for path, _ in self.calls if path.endswith('/inputs')]), 1)

    async def test_requested_hold_observes_growth_without_reopening(self):
        held = await control.assess(self.svc, self.identity, 'old', .65, self.api)
        await control.notify(self.svc, held, self.api)
        control.request(self.svc, 'coin', 'old', 'Continue generated work.', 'handoff')
        # The save turn keeps growing while the committed refresh waits: a
        # diagnostic must see the real pressure, not the notice-time value.
        self.used = 125000
        self.assertIsNone(await self.advance())
        record = self.record()
        self.assertEqual(record['state'], 'requested')
        self.assertEqual(record['used'], 125000)
        self.assertAlmostEqual(record['ratio'], 125000 / 131072)
        self.assertTrue(record['near_ceiling'])

    async def test_requested_refresh_advances_when_the_execution_cannot_yield(self):
        held = await control.assess(self.svc, self.identity, 'old', .65, self.api)
        await control.notify(self.svc, held, self.api)
        control.request(self.svc, 'coin', 'old', 'Continue generated work.', 'handoff')
        self.backdate()
        self.busy = False
        # The only outstanding request is the refresh notice itself, and the
        # engine has already refused that turn repeatedly with no token growth.
        self.requests = [{'id': self.notice(), 'state': 'running', 'attempts': 3,
                          'inference_failure': 'inference_error'}]
        result = await self.advance()
        self.assertEqual(result['execution'], 'new')
        self.assertEqual(self.instances['old']['state'], 'stopped')
        self.assertEqual(len(self.inputs['instances/new/inputs']), 1)
        self.assertIn('Continue generated work.', list(self.inputs['instances/new/inputs'].values())[0]['text'])
        self.assertEqual(self.record()['state'], 'complete')

    async def test_requested_refresh_waits_for_measured_progress(self):
        held = await control.assess(self.svc, self.identity, 'old', .65, self.api)
        await control.notify(self.svc, held, self.api)
        control.request(self.svc, 'coin', 'old', 'Continue generated work.', 'handoff')
        self.backdate()
        self.requests = [{'id': self.notice(), 'state': 'running', 'attempts': 3}]
        # A live engine job is work, however long it has been running.
        self.busy = True
        self.assertIsNone(await self.advance())
        # Committed growth also resets the stall clock while the engine is idle.
        self.busy = False
        self.used = 100000
        self.assertIsNone(await self.advance())
        self.assertNotIn('new', self.instances)

    async def test_requested_refresh_waits_for_repeated_failure_and_other_work(self):
        held = await control.assess(self.svc, self.identity, 'old', .65, self.api)
        await control.notify(self.svc, held, self.api)
        control.request(self.svc, 'coin', 'old', 'Continue generated work.', 'handoff')
        self.backdate()
        self.busy = False
        self.requests = [{'id': self.notice(), 'state': 'running', 'attempts': 1}]
        self.assertIsNone(await self.advance())
        self.requests = [{'id': self.notice(), 'state': 'running', 'attempts': 3},
                         {'id': 'work', 'state': 'queued'}]
        self.assertIsNone(await self.advance())
        self.assertNotIn('new', self.instances)

    async def test_refresh_waits_for_active_turn_and_continues_without_external_event(self):
        receipt = control.request(self.svc, 'coin', 'old', 'Read what/is/the/plan.md; verify step 2.', 'handoff-1')
        self.assertTrue(receipt['accepted'])
        self.assertIsNone(await self.advance())
        self.assertNotIn('new', self.instances)
        self.busy = False
        result = await self.advance()
        self.assertEqual(result['execution'], 'new')
        self.assertEqual(self.instances['old']['state'], 'stopped')
        inputs = list(self.inputs['instances/new/inputs'].values())
        self.assertEqual(len(inputs), 1)
        self.assertIn('verify step 2', inputs[0]['text'])
        self.assertEqual(inputs[0]['text'].count('Read what/is/the/plan.md; verify step 2.'), 1)
        self.assertFalse(inputs[0]['context']['preserve_native_history'])
        self.assertEqual(self.record()['state'], 'complete')
        self.assertIsNone(await self.advance('new'))
        self.assertEqual(len(self.inputs['instances/new/inputs']), 1)

    async def test_lost_create_or_input_ack_recovers_one_successor_and_one_input(self):
        for failing in ('instances', 'instances/new/inputs'):
            with self.subTest(failing=failing):
                # Each subtest gets a fully independent generated state root.
                self.setUp()
                self.busy = False
                control.request(self.svc, 'coin', 'old', 'Continue generated work.', 'handoff')
                self.fail = failing
                with self.assertRaises(OSError):
                    await self.advance()
                owner = 'new' if self.record()['state'] == 'bound' else 'old'
                restarted = {'root': self.root, 'config': {'context_guard_enabled': False}}
                await self.advance(owner, restarted)
                self.assertEqual(set(self.instances), {'old', 'new'})
                self.assertEqual(len(self.inputs['instances/new/inputs']), 1)
                self.assertEqual(self.record()['state'], 'complete')

    async def test_user_holds_survive_pending_and_bound_refresh(self):
        control.request(self.svc, 'coin', 'old', 'Continue generated work.', 'handoff')
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'coin', {**self.identity, 'state': 'paused'})
        self.assertIsNone(await self.advance())
        self.assertNotIn('new', self.instances)
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'coin', self.identity)
        self.busy = False
        self.pause_after_stop = True
        self.assertIsNone(await self.advance())
        self.assertIsNone(await self.advance('new'))
        self.assertNotIn('instances/new/inputs', self.inputs)
        self.assertEqual(self.instances['new']['state'], 'paused')

    async def test_retired_execution_hold_reopens_for_its_successor(self):
        control.request(self.svc, 'coin', 'old', 'Continue generated work.', 'handoff')
        self.assertEqual(self.record()['state'], 'requested')
        # An exhaustion respawn rebinds the identity outside this authority; the
        # committed hold still names the retired execution.
        successor = {**self.identity, 'instance': 'new'}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'coin', successor)
            dbs.put(db, 'actors', 'new', {'execution': 'new', 'identity': 'coin', 'ephemeral': False})
        self.instances['new'] = {'id': 'new', 'state': 'idle'}
        with dbs.connect(self.root) as db:
            self.assertEqual(control.current(db, successor, 'new')['state'], 'open')
        held = await control.assess(self.svc, successor, 'new', .65, self.api)
        self.assertIsNone(held)
        self.assertIsNone(await control.advance(self.svc, 'new', 'completion', self.api,
                                                lambda _s, st, *_a, **_kw: dict(st), lambda *_a: 'later'))

    async def test_successor_transition_stays_held_for_the_execution_it_creates(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'context_controls', 'coin', {
                'id': 'coin', 'instance': 'old', 'execution': 'new', 'state': 'creating', 'used': 0})
        with dbs.connect(self.root) as db:
            self.assertEqual(control.current(db, self.identity, 'new')['state'], 'creating')
            self.assertEqual(control.current(db, self.identity, 'old')['state'], 'creating')
            self.assertEqual(control.current(db, self.identity, 'later')['state'], 'open')

    async def test_tool_is_caller_bound_and_handoff_replay_is_immutable(self):
        actor = {'execution': 'old', 'identity': 'coin', 'ephemeral': False}
        with patch.object(service, 'runtime', self.api):
            receipt = await service.tool(self.svc, actor, 'refresh_context', {'id': 'handoff', 'handoff': 'GENERATED_PRIVATE_STATE'})
            self.assertNotIn('GENERATED_PRIVATE_STATE', json.dumps(receipt))
            self.assertEqual(receipt, await service.tool(self.svc, actor, 'refresh_context', {'id': 'handoff', 'handoff': 'GENERATED_PRIVATE_STATE'}))
            with self.assertRaisesRegex(ValueError, 'different context refresh'):
                await service.tool(self.svc, actor, 'refresh_context', {'id': 'handoff', 'handoff': 'changed'})
            # Omitting id auto-generates a deterministic idempotency key on a fresh execution.
            self.setUp()
            auto1 = await service.tool(self.svc, actor, 'refresh_context', {'handoff': 'Resume from plan.'})
            auto2 = await service.tool(self.svc, actor, 'refresh_context', {'handoff': 'Resume from plan.'})
            self.assertEqual(auto1, auto2)
            self.assertTrue(auto1['id'].startswith('refresh_'))
        with self.assertRaisesRegex(ValueError, 'only the active'):
            control.request(self.svc, 'coin', 'foreign', 'text', 'handoff')

    async def test_manual_refresh_emits_durable_context_refreshed_event(self):
        handoff = 'PRIVATE_HANDOFF_SENTINEL continue at what/is/the/plan.md'
        control.request(self.svc, 'coin', 'old', handoff, 'handoff-event')
        self.busy = False
        result = await self.advance()
        self.assertEqual(result['action'], 'rolled_over')
        with dbs.connect(self.root) as db:
            events = [event for event in dbs.events(db, 'agent.lifecycle')
                      if event['type'] == 'context.refreshed']
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event['stream'], 'agent.lifecycle')
        self.assertEqual(event['publisher'], 'runtime')
        payload = event['payload']
        self.assertEqual(payload['identity'], 'coin')
        self.assertEqual(payload['kind'], 'persistent')
        self.assertEqual(payload['cause'], 'manual_refresh')
        self.assertEqual(payload['previous_execution'], 'old')
        self.assertEqual(payload['new_execution'], 'new')
        self.assertNotIn(handoff, json.dumps(payload))
        self.assertNotIn('PRIVATE_HANDOFF_SENTINEL', payload['handoff_summary'])
        self.assertIn('chars', payload['handoff_summary'])

    async def test_context_pressure_refresh_emits_context_refreshed_cause(self):
        first = await self.advance()
        self.assertEqual(first['action'], 'yield_requested')
        self.busy = False
        result = await self.advance()
        self.assertEqual(result['action'], 'rolled_over')
        with dbs.connect(self.root) as db:
            events = [event for event in dbs.events(db, 'agent.lifecycle')
                      if event['type'] == 'context.refreshed']
        self.assertEqual(len(events), 1)
        payload = events[0]['payload']
        self.assertEqual(payload['cause'], 'context_pressure')
        self.assertEqual(payload['previous_execution'], 'old')
        self.assertEqual(payload['new_execution'], 'new')
        self.assertEqual(payload['identity'], 'coin')

    async def test_existing_pressure_notice_migrates_without_reinjection(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'context_resets', 'coin', {'instance': 'old', 'phase': 'yielding',
                    'used_tokens': 90000, 'context_limit': 131072, 'ratio': .69})
        await self.advance()
        self.assertEqual(self.record()['state'], 'draining')
        self.assertFalse(any(p.endswith('/inputs') for p, _ in self.calls))
        with dbs.connect(self.root) as db:
            self.assertIsNone(dbs.get(db, 'context_resets', 'coin'))

    async def test_child_can_settle_under_parent_pause_and_still_call_tools(self):
        actor = {'execution': 'child', 'identity': 'coin', 'ephemeral': True}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'coin', {**self.identity, 'state': 'paused'})
            dbs.put(db, 'ephemera', 'child', {'id': 'child', 'parent': 'coin', 'station': 'desk',
                    'state': 'running', 'completion': 'explicit', 'options': {}})
            dbs.put(db, 'streams', 'agent.messages', {'id': 'agent.messages'})
        self.instances['child'] = {'id': 'child', 'state': 'idle'}
        from unittest.mock import AsyncMock
        with patch.object(service, 'runtime', self.api), patch.object(
                service.execution_state, 'control', new=AsyncMock(return_value={'phase': 'complete'})) as settle:
            receipt = await service.tool(self.svc, actor, 'complete_job', {'result': 'Generated finished result.'})
            self.assertEqual(receipt['state'], 'complete')
            settle.assert_awaited_once()
            # Commit 93079865 deliberately keeps an active child's tools available
            # while its parent Coin is paused; only settlement was previously allowed.
            sent = await service.tool(self.svc, actor, 'send_message', {'to': 'coin', 'text': 'more work'})
            self.assertTrue(sent['accepted'])

    async def test_local_persistent_identity_defaults_to_no_compaction_and_refresh_warning(self):
        async def api(svc, path, body=None):
            if path == 'capabilities':
                return {
                    'execution_protocol': 2,
                    'input_modes': ['inject', 'queue'],
                    'execution_status_versions': [1],
                    'control_protocol': 1,
                }
            if path == 'health':
                return {'ok': True}
            if path == 'backends':
                return {
                    'local': {'location': 'local', 'context': 131072, 'output': 8192},
                    'hosted': {'location': 'hosted', 'provider': 'github-copilot', 'context': 131072, 'output': 8192},
                }
            if path == 'instances':
                self.instances.setdefault(body['id'], {**body, 'state': 'idle'})
                return self.instances[body['id']]
            if path == 'telemetry':
                return {'instances': {iid: {'prompt_tokens': 106000, 'active': True} for iid in self.instances}}
            if path.endswith('/status'):
                ident = path.split('/')[1]
                if ident not in self.instances:
                    raise ValueError('HTTP 404: not found')
                return {'instance': self.instances[ident], 'revision': 1, 'phase': 'running', 'requests': []}
            if path.endswith('/inputs'):
                self.inputs.setdefault(path, {}).setdefault(body['id'], body)
            return {}

        self.svc['token'] = 'generated-token'
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'hosted_desk', {
                'id': 'hosted_desk', 'directory': self.temp.name, 'allowed_providers': ['local', 'github-copilot'],
            })
        with patch.object(service, 'runtime', api):
            local_ident = await service.identity_create(self.svc, {
                'id': 'fresh_local', 'station': 'desk', 'backend': 'local', 'context': 'Local agent.',
            })
            hosted_ident = await service.identity_create(self.svc, {
                'id': 'fresh_hosted', 'station': 'hosted_desk', 'backend': 'hosted', 'context': 'Hosted agent.',
            })
            explicit_local = await service.identity_create(self.svc, {
                'id': 'explicit_local', 'station': 'desk', 'backend': 'local',
                'compaction': True, 'context': 'Explicit compacting local agent.',
            })
        self.assertFalse(local_ident['compaction'])
        self.assertEqual(local_ident['definition']['context_reset_threshold'], 0.80)
        local_cfg = json.loads((self.root / 'identities' / 'fresh_local' / 'agent.json').read_text())
        self.assertFalse(local_cfg['compaction'])
        self.assertEqual(local_cfg['context_reset_threshold'], 0.80)

        self.assertTrue(hosted_ident['compaction'])
        self.assertNotIn('context_reset_threshold', hosted_ident['definition'])
        self.assertTrue(explicit_local['compaction'])
        self.assertNotIn('context_reset_threshold', explicit_local['definition'])

        # Periodic pressure sweep injects the save/refresh warning automatically with zero per-agent config.
        await control.advance(
            self.svc, local_ident['instance'], 'pressure', api,
            lambda _s, st, *_a, **_kw: dict(st), lambda *_a: 'next',
        )
        admitted = list(self.inputs['instances/' + local_ident['instance'] + '/inputs'].values())
        self.assertEqual(len(admitted), 1)
        self.assertIn('refresh_context', admitted[0]['text'])
        self.assertIn('Code Mode', admitted[0]['text'])
