import asyncio
import base64
import json
from pathlib import Path
import tempfile
import unittest

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from cointos_scheduler import activity, service, store


def ev(kind, session='ses-1', **data):
    return {'type': kind, 'data': {'sessionID': session, **data}}


class StepTests(unittest.TestCase):
    def run_events(self, *events):
        state, now = None, 100.0
        for event in events:
            now += 1
            state = activity.step(state, event, now) or state
        return state

    def test_a_turn_moves_through_model_tool_thinking_writing_and_back_to_idle(self):
        s = activity.step(None, ev('session.execution.started'), 1.0)
        self.assertEqual((s['busy'], s['doing'], s['turn_since']), (True, 'model', 1.0))
        s = activity.step(s, ev('session.tool.input.started', id='t1', name='bash'), 2.0)
        self.assertEqual((s['doing'], s['tool'], s['since'], s['tools']), ('tool', 'bash', 2.0, ['bash']))
        s = activity.step(s, ev('session.tool.success', id='t1', content='private output'), 3.0)
        self.assertEqual((s['doing'], s['tool']), ('model', None))
        s = activity.step(s, ev('session.reasoning.started'), 4.0)
        self.assertEqual(s['doing'], 'thinking')
        s = activity.step(s, ev('session.text.started'), 5.0)
        self.assertEqual((s['doing'], s['turn_since'], s['tools']), ('writing', 1.0, ['bash']))
        s = activity.step(s, ev('session.execution.succeeded'), 6.0)
        self.assertEqual((s['busy'], s['doing'], s['turn_since']), (False, 'idle', None))

    def test_records_hold_no_content_and_only_well_formed_tool_names(self):
        s = self.run_events(ev('session.execution.started'),
                            ev('session.tool.input.started', name='rm -rf /home/someone'),
                            ev('session.tool.called', input={'command': 'secret'}),
                            ev('session.text.delta', delta='private words'))
        self.assertEqual(set(s), {'busy', 'doing', 'tool', 'since', 'turn_since', 'tools'})
        self.assertEqual((s['doing'], s['tool'], s['tools']), ('tool', None, []))
        self.assertNotIn('secret', json.dumps(s))
        self.assertNotIn('private', json.dumps(s))

    def test_recent_tools_keep_the_last_five_and_a_new_turn_starts_fresh(self):
        events = [ev('session.execution.started')] + [ev('session.tool.input.started', name=f'tool{i}') for i in range(7)]
        s = self.run_events(*events)
        self.assertEqual(s['tools'], ['tool2', 'tool3', 'tool4', 'tool5', 'tool6'])
        s = activity.step(s, ev('session.execution.succeeded'), 200.0)
        s = activity.step(s, ev('session.step.started'), 201.0)
        self.assertEqual((s['busy'], s['turn_since'], s['tools']), (True, 201.0, []))

    def test_repeated_or_unrelated_events_change_nothing(self):
        s = activity.step(None, ev('session.reasoning.started'), 1.0)
        self.assertIsNone(activity.step(s, ev('session.reasoning.started'), 2.0))
        self.assertIsNone(activity.step(s, ev('session.reasoning.delta', delta='x'), 2.0))
        self.assertIsNone(activity.step(None, ev('session.execution.succeeded'), 2.0))


class TrackerTests(unittest.IsolatedAsyncioTestCase):
    async def changed_until(self, tracker, predicate):
        while not predicate():
            tracker.changed.clear()
            await asyncio.wait_for(tracker.changed.wait(), 5)

    async def test_follows_a_native_stream_with_auth_and_forgets_when_it_ends(self):
        release = asyncio.Event()
        seen_auth = []

        async def events(request):
            seen_auth.append(request.headers.get('Authorization'))
            response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
            await response.prepare(request)
            for event in (ev('server.connected', session=None), ev('session.execution.started'),
                          ev('session.tool.input.started', name='other', session='ses-2'),
                          ev('session.tool.input.started', id='t1', name='bash'),
                          ev('session.tool.success', id='t1', content='x' * 3_000_000),
                          ev('session.reasoning.started')):
                await response.write(b'data: ' + json.dumps(event).encode() + b'\n\n')
            await release.wait()
            return response

        app = web.Application()
        app.router.add_get('/api/event', events)
        async with TestServer(app) as server:
            with tempfile.TemporaryDirectory() as root:
                root = Path(root)
                (root / 'instances' / 'inst-a').mkdir(parents=True)
                (root / 'instances' / 'inst-a' / 'password').write_text('pw')
                tracker = activity.Tracker(root)
                tracker.reconcile({'inst-a': (str(server.make_url('')).rstrip('/'), 'ses-1')})
                try:
                    await self.changed_until(tracker, lambda: (tracker.get('inst-a', 'ses-1') or {}).get('doing') == 'thinking')
                    now = tracker.get('inst-a', 'ses-1')
                    self.assertEqual((now['busy'], now['tools']), (True, ['bash']))
                    self.assertIsNone(tracker.get('inst-a', 'ses-other'))
                    self.assertEqual(seen_auth[0], 'Basic ' + base64.b64encode(b'opencode:pw').decode())
                    release.set()
                    await self.changed_until(tracker, lambda: tracker.get('inst-a', 'ses-1') is None)
                finally:
                    tracker.reconcile({})
                    await asyncio.gather(*[t for _, t in list(tracker.tasks.values())], return_exceptions=True)


class StatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_instance_status_reports_the_current_session_activity(self):
        with tempfile.TemporaryDirectory() as root:
            app = service.application(root, {'backends': {}}, 'http://127.0.0.1')
            with store.transaction(app['service']['root']) as db:
                store.put(db, 'instances', 'inst-a', {'id': 'inst-a', 'state': 'stopped', 'session': 'ses-1', 'lifetime': 'identity', 'backend': 'none'})
            async with TestClient(TestServer(app)) as client:
                auth = {'Authorization': 'Bearer ' + app['service']['token']}
                tracker = app['service']['activity']
                tracker.state['inst-a'] = dict(activity.idle(), busy=True, doing='tool', tool='bash', session='ses-1')
                status = await (await client.get('/instances/inst-a/status', headers=auth)).json()
                self.assertEqual((status['activity']['doing'], status['activity']['tool']), ('tool', 'bash'))
                self.assertNotIn('session', status['activity'])
                tracker.state['inst-a']['session'] = 'ses-old'
                status = await (await client.get('/instances/inst-a/status', headers=auth)).json()
                self.assertIsNone(status['activity'])


if __name__ == '__main__':
    unittest.main()
