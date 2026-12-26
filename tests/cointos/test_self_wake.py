import asyncio
import contextlib
import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cointos import self_wake, service, storage as dbs


def test_load_weighting():
    def p(*args):
        return self_wake.probability(*args, 8, None)
    peak = p(2, True, 0, 0, 0, 0, 1800)
    assert peak == 12 / 180
    assert p(14, True, 0, 0, 0, 0, 1800) == peak / 3
    assert p(2, False, 0, 0, 0, 0, 1800) == 8 / 180
    assert p(2, True, 50, .5, 1, 1, 1200) == peak / 56
    assert not p(2, True, 100, 0, 0, 0, 1800)
    assert not p(2, True, 0, 1, 0, 0, 1800)
    assert not p(2, True, 0, 0, 0, 0, 600)


def test_week_of_draws():
    for daily in (8, 16):
        for local in (True, False):
            rng = random.Random(123)
            wakes = []
            for m in range(7 * 1440):
                if len(wakes) >= daily and wakes[-daily] > m - 1440:
                    continue
                hour = m // 60 % 24
                elapsed = (m - wakes[-1]) * 60 if wakes else None
                if rng.random() < self_wake.probability(hour, local, 15, .35, 0, 0,
                                                        elapsed or 1800, daily, elapsed):
                    wakes.append(m)
            day = sum(7 <= m // 60 % 24 < 23 for m in wakes)
            assert 0.85 * daily * 7 <= len(wakes) <= daily * 7
            assert .4 < day / len(wakes) < .75


class SelfWake(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = dbs.initialize(Path(temp.name))
        self.state = {'root': self.root, 'wake': asyncio.Event()}
        self.identity = {'id': 'a', 'instance': 'one', 'state': 'active', 'backend_location': 'local',
                         'definition': {'self_wake': True}}
        self.status = {'instance': {'id': 'one'}, 'phase': 'idle', 'revision': 2, 'requests': []}
        self.telemetry = {'generation': {'queued': 0, 'running': 0}}
        self.save()
        self.start(patch('cointos.self_wake.time', wraps=time)).time.return_value = int(time.time())
        self.start(patch.object(self_wake.os, 'getloadavg', return_value=(0, 0, 0)))
        self.host = self.start(patch.object(self_wake.telemetry, 'host', return_value={'gpu_busy_percent': 0}))
        self.draw = self.start(patch.object(self_wake.random, 'Random')).return_value.random
        self.draw.return_value = 0
        self.api = self.start(patch.object(self_wake, '_sample', side_effect=self.sample))

    def start(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    async def sample(self, state, path):
        return self.telemetry if path == 'telemetry' else self.status

    def save(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'a', self.identity)

    async def poll(self):
        await self_wake.poll(self.state, service.publish_tx, service._notify_event)

    async def test_default_and_explicit_holds_have_no_sensor_or_http_work(self):
        for state, definition in [('active', {}), ('active', {'self_wake': False}),
                                  ('paused', {'self_wake': True}), ('stopped', {'self_wake': True}),
                                  ('deleted', {'self_wake': True})]:
            self.identity.update(state=state, definition=definition)
            self.save()
            self.state.pop('_self_wake_sample', None)
            await self.poll()
        self.api.assert_not_called()
        self.host.assert_not_called()
        self.draw.assert_not_called()

    async def test_unknown_busy_recent_and_context_hold(self):
        for phase in ('running', 'waiting', 'paused', 'queued', 'interrupted', 'unknown'):
            self.status['phase'] = phase
            self.state.pop('_self_wake_sample', None)
            await self.poll()
        self.status.update(phase='idle', requests=[{'completed_at': time.time()}])
        self.state.pop('_self_wake_sample', None)
        await self.poll()
        self.status['requests'] = []
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'context_controls', 'a', {'instance': 'one', 'state': 'draining'})
        self.state.pop('_self_wake_sample', None)
        await self.poll()
        self.assertFalse(self.state['wake'].is_set())

    async def test_import_and_pressure_suppress_publication(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'imports', 'a', {'state': 'staged'})
        await self.poll()
        self.assertFalse(self.state['wake'].is_set())
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'imports', 'a', {'state': 'active'})
        self.state.pop('_self_wake_sample')
        self.telemetry['generation']['queued'] = 100
        self.draw.return_value = 0.001
        await self.poll()
        self.assertFalse(self.state['wake'].is_set())
        self.state.pop('_self_wake_sample')
        self.telemetry['generation']['queued'] = 0
        await self.poll()
        self.assertTrue(self.state['wake'].is_set())

    async def test_recheck_during_observation(self):
        async def replace(state, path):
            if path.endswith('/status'):
                self.identity['instance'] = 'replacement'
                self.save()
            return await self.sample(state, path)
        self.api.side_effect = replace
        await self.poll()
        self.assertFalse(self.state['wake'].is_set())

    async def test_delivery_backlog_replay_disable(self):
        await asyncio.gather(self.poll(), self.poll())
        self.assertEqual(self.api.await_count, 2)
        self.assertTrue(self.state['wake'].is_set())
        with dbs.transaction(self.root) as db:
            self.assertIsNone(self_wake.publish_if_current(db, self.identity, 123, service.publish_tx))
        service.configure_identity_flag(self.state, 'a', {'self_wake': False}, 'self_wake')
        with contextlib.closing(dbs.reader(self.root)) as db:
            self.assertEqual(db.execute('SELECT status FROM deliveries').fetchone()[0], 'cancelled')
        service.configure_identity_flag(self.state, 'a', {'self_wake': True}, 'self_wake')
        self.state.pop('_self_wake_sample')
        await self.poll()
        with contextlib.closing(dbs.reader(self.root)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM events').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 1)

    async def test_rolling_budget_survives_restart_disable_and_payload_scrub(self):
        self.identity['definition']['self_wake_per_day'] = 1
        self.save()
        await self.poll()
        start = self_wake.time.time()
        for enabled in (False, True):
            service.configure_identity_flag(self.state, 'a', {'self_wake': enabled}, 'self_wake')
        with dbs.transaction(self.root) as db:
            db.execute("UPDATE events SET payload='{}'")
            self.assertEqual(self_wake.usage(db, 'ab', start)[0], 0)
            self_wake.time.time.return_value = start + 86399
            self.assertIsNone(self_wake.publish_if_current(db, self.identity, int((start + 86399)//60), service.publish_tx))
        for delta, count in ((86399, 1), (86400, 2)):
            self.state.pop('_self_wake_sample')
            self_wake.time.time.return_value = start + delta
            await self.poll()
            with contextlib.closing(dbs.reader(self.root)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM events').fetchone()[0], count)
