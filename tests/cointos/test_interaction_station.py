"""Interaction station notification routing and its Hub endpoints."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import pytest
from aiohttp import web

from cointos import chat, hub_channel, interaction_station, service, storage
from tests.cointos import test_nested_ephemera as fixtures

pytestmark = pytest.mark.usefixtures('event_connections')


class StationAuthority(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = storage.initialize(Path(self.tmp.name))

    def test_claim_switching_and_emergency_alarms(self):
        self.assertIsNone(interaction_station.current(self.root))
        # Default-open: notifications work before any station is claimed.
        self.assertTrue(interaction_station.should_notify(self.root, 'android'))
        self.assertTrue(interaction_station.should_notify(self.root, 'desktop'))
        self.assertTrue(interaction_station.should_notify(self.root, 'desktop', is_alarm=True))

        claimed = interaction_station.claim(self.root, 'android', reason='open', now=1700000000.5)
        self.assertEqual(claimed, {
            'station': 'android', 'updated_at': 1700000000.5,
            'reason': 'open', 'capabilities': [],
        })
        self.assertEqual(interaction_station.current(self.root), claimed)
        with storage.transaction(self.root) as db:
            self.assertEqual(storage.get(db, 'interaction_station', 'active'), claimed)
        self.assertTrue(interaction_station.should_notify(self.root, 'android'))
        self.assertFalse(interaction_station.should_notify(self.root, 'desktop'))
        self.assertTrue(interaction_station.should_notify(self.root, 'desktop', is_alarm=True))

        switched = interaction_station.claim(self.root, 'desktop', reason='focus', now=1700000100.0)
        self.assertEqual(switched['station'], 'desktop')
        self.assertFalse(interaction_station.should_notify(self.root, 'android'))
        self.assertTrue(interaction_station.should_notify(self.root, 'android', is_alarm=True))
        self.assertTrue(interaction_station.should_notify(self.root, 'desktop'))

        back = interaction_station.claim(self.root, 'android', reason='manual', now=1700000200)
        self.assertEqual(back['station'], 'android')
        self.assertFalse(interaction_station.should_notify(self.root, 'desktop'))
        self.assertTrue(interaction_station.should_notify(self.root, 'desktop', is_alarm=True))
        self.assertTrue(interaction_station.should_notify(self.root, 'android'))

    def test_future_station_ids_and_input_validation(self):
        record = interaction_station.claim(self.root, 'watch', reason='send', now=1)
        self.assertEqual(record['station'], 'watch')
        self.assertEqual(record['capabilities'], [])
        with self.assertRaises(ValueError):
            interaction_station.claim(self.root, '   ')
        with self.assertRaises(ValueError):
            interaction_station.claim(self.root, 'android', reason='unknown')


class StationEndpoints(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.NestedEphemera.asyncSetUp
    post = fixtures.NestedEphemera.post
    get = fixtures.NestedEphemera.get
    actor_headers = fixtures.NestedEphemera.actor_headers

    def publish_chat(self, root, text, operation, *, alarm=False):
        payload = {'to': chat.ADDRESS, 'text': text}
        if alarm:
            payload.update(alarm=True, alarm_title='Alert')
        with storage.transaction(root) as db:
            storage.put(db, 'streams', chat.STREAM, {'id': chat.STREAM})
            return service.publish_tx(db, chat.STREAM, 'message.sent', payload, 'librarian', operation)

    async def test_loopback_station_and_filtered_inbox_cursor(self):
        state = self.app['service']
        root = state['root']
        state['config']['dashboard_local_controls'] = True
        baseline = chat.inbox(root, 0, 0)['cursor']

        async with self.http.get(self.url + '/dashboard/chat/station') as response:
            self.assertEqual(response.status, 200)
            self.assertIsNone(await response.json())

        # No station claimed yet: default-open keeps notifications flowing.
        first = self.publish_chat(root, 'default open', 'station-default-open')
        async with self.http.get(self.url + f'/dashboard/chat/inbox?after={baseline}&station=desktop') as response:
            page = await response.json()
        self.assertEqual([m['text'] for m in page['messages']], ['default open'])
        self.assertGreaterEqual(page['cursor'], first['seq'])
        cursor = page['cursor']

        async with self.http.post(
            self.url + '/dashboard/chat/station',
            json={'station': 'android', 'reason': 'open'},
            headers={'Origin': self.url},
        ) as response:
            self.assertEqual(response.status, 200)
            record = await response.json()
        self.assertEqual(record['station'], 'android')
        self.assertEqual(record['reason'], 'open')
        self.assertIsInstance(record['updated_at'], float)
        self.assertEqual(record['capabilities'], [])
        self.assertEqual(interaction_station.current(root), record)
        async with self.http.get(self.url + '/dashboard/chat/station') as response:
            self.assertEqual(await response.json(), record)

        normal1 = self.publish_chat(root, 'android normal', 'station-android-normal')
        alarm1 = self.publish_chat(root, 'emergency one', 'station-alarm-one', alarm=True)
        async with self.http.get(
            self.url + f'/dashboard/chat/inbox?after={cursor}&station=android'
        ) as response:
            page = await response.json()
        self.assertEqual([m['text'] for m in page['messages']], ['android normal', 'emergency one'])
        active_cursor = page['cursor']

        # Desktop is not active: only the alarm is delivered and the cursor skips normal1.
        async with self.http.get(
            self.url + f'/dashboard/chat/inbox?after={cursor}&station=desktop'
        ) as response:
            page = await response.json()
        self.assertEqual([m['text'] for m in page['messages']], ['emergency one'])
        self.assertTrue(page['messages'][0]['alarm'])
        skipped_cursor = page['cursor']
        self.assertGreaterEqual(skipped_cursor, alarm1['seq'])
        self.assertGreater(skipped_cursor, normal1['seq'])

        normal2 = self.publish_chat(root, 'android normal 2', 'station-android-normal-2')
        alarm2 = self.publish_chat(root, 'emergency two', 'station-alarm-two', alarm=True)
        async with self.http.get(
            self.url + f'/dashboard/chat/inbox?after={skipped_cursor}&station=desktop'
        ) as response:
            page = await response.json()
        self.assertEqual([m['text'] for m in page['messages']], ['emergency two'])
        skipped_cursor = page['cursor']
        self.assertGreater(skipped_cursor, normal2['seq'])
        self.assertGreaterEqual(skipped_cursor, alarm2['seq'])

        async with self.http.post(
            self.url + '/dashboard/chat/station',
            json={'station': 'desktop', 'reason': 'focus'},
            headers={'Origin': self.url},
        ) as response:
            self.assertEqual((await response.json())['station'], 'desktop')
        # Switching to desktop must not replay messages suppressed while android was active.
        async with self.http.get(
            self.url + f'/dashboard/chat/inbox?after={skipped_cursor}&station=desktop'
        ) as response:
            page = await response.json()
        self.assertEqual(page['messages'], [])

        normal3 = self.publish_chat(root, 'desktop normal', 'station-desktop-normal')
        async with self.http.get(
            self.url + f'/dashboard/chat/inbox?after={skipped_cursor}&station=desktop'
        ) as response:
            page = await response.json()
        self.assertEqual([m['text'] for m in page['messages']], ['desktop normal'])
        desktop_cursor = page['cursor']
        self.assertGreaterEqual(desktop_cursor, normal3['seq'])

        # Desktop is active now, so android receives no non-alarm messages.
        async with self.http.get(
            self.url + f'/dashboard/chat/inbox?after={desktop_cursor}&station=android'
        ) as response:
            page = await response.json()
        self.assertEqual(page['messages'], [])
        android_cursor = page['cursor']

        self.publish_chat(root, 'desktop normal hidden from android', 'station-desktop-hidden')
        async with self.http.get(
            self.url + f'/dashboard/chat/inbox?after={android_cursor}&station=android'
        ) as response:
            page = await response.json()
        self.assertEqual(page['messages'], [])

        self.publish_chat(root, 'emergency three', 'station-alarm-three', alarm=True)
        async with self.http.get(
            self.url + f'/dashboard/chat/inbox?after={android_cursor}&station=android'
        ) as response:
            page = await response.json()
        self.assertEqual([m['text'] for m in page['messages']], ['emergency three'])

    async def test_message_station_hint_claims_station(self):
        state = self.app['service']
        state['config']['dashboard_local_controls'] = True
        origin = {'Origin': self.url}
        async with self.http.post(
            self.url + '/dashboard/chat/messages',
            json={'id': 'station-send-body', 'to': 'planner', 'text': 'Body hint', 'station': 'desktop'},
            headers=origin,
        ) as response:
            self.assertEqual(response.status, 200)
        current = interaction_station.current(state['root'])
        self.assertEqual((current['station'], current['reason']), ('desktop', 'send'))
        async with self.http.post(
            self.url + '/dashboard/chat/messages',
            json={'id': 'station-send-header', 'to': 'planner', 'text': 'Header hint'},
            headers={**origin, 'X-CointOS-Station': 'android'},
        ) as response:
            self.assertEqual(response.status, 200)
        current = interaction_station.current(state['root'])
        self.assertEqual((current['station'], current['reason']), ('android', 'send'))

    async def test_paired_station_and_inbox_endpoints(self):
        state = self.app['service']
        root = state['root']
        self.assertIn('station', hub_channel.ROUTES)

        async def dispatch(route, method='GET', body=None):
            async def chunks(_):
                if body is not None:
                    yield json.dumps(body).encode()
            response = await hub_channel.dispatch(
                state, service._chat, {'method': method, 'route': route},
                SimpleNamespace(iter_chunked=chunks),
            )
            return response.status, json.loads(response.body) if response.body else None

        status, record = await dispatch('station')
        self.assertEqual((status, record), (200, None))
        status, record = await dispatch('station', 'POST', {'station': 'android', 'reason': 'open'})
        self.assertEqual(status, 200)
        self.assertEqual((record['station'], record['reason']), ('android', 'open'))
        status, current = await dispatch('station')
        self.assertEqual((status, current), (200, record))

        baseline = chat.inbox(root, 0, 0)['cursor']
        self.publish_chat(root, 'paired normal', 'paired-station-normal')
        self.publish_chat(root, 'paired alarm', 'paired-station-alarm', alarm=True)
        status, page = await dispatch(f'inbox?after={baseline}&station=desktop')
        self.assertEqual(status, 200)
        self.assertEqual([m['text'] for m in page['messages']], ['paired alarm'])
        self.assertTrue(page['messages'][0]['alarm'])

    async def test_unpaired_preview_inbox_and_station_remain_hidden(self):
        state = self.app['service']
        for route in ('inbox', 'station'):
            request = SimpleNamespace(method='GET', query={'after': '0', 'station': 'android'})
            with self.assertRaises(web.HTTPNotFound):
                await service._chat(request, state, ['dashboard', 'chat', route], {},
                                    paired=False, loopback=False)
