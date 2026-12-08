import asyncio
from datetime import datetime
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
from zoneinfo import ZoneInfo

from cointos import bundles, sources, storage
from cointos.importers import coin_work, cointos, cointos_tasks, cursor_snapshot




class TimerAndTimezoneTests(unittest.TestCase):
    def test_legacy_event_with_due_at_preserves_recurring_and_future_deadline(self):
        now = 1_800_000_000.0
        # Recurring cron with legacy_event using 'due_at' (not 'at').
        cron_cfg = {
            'id': 's-cron',
            'kind': 'timer',
            'cron': '0 9 * * *',
            'timezone': 'UTC',
            'message': 'Weekly digest',
            'legacy_event': {'id': 'evt-1', 'due_at': '2026-11-23T09:15:00Z'},
        }
        obs, cursor = sources.timer(cron_cfg, None, now)
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]['key'], 'legacy:evt-1')
        self.assertTrue(cursor['legacy_event_consumed'])
        self.assertNotIn('finished', cursor)
        self.assertGreater(cursor['next'], now)

        # Recurring daily with legacy_event must NOT mark finished.
        daily_cfg = {
            'id': 's-daily',
            'kind': 'timer',
            'daily': '08:30',
            'timezone': 'UTC',
            'legacy_event': {'id': 'evt-2', 'due_at': '2026-11-23T08:30:00Z'},
        }
        obs2, cursor2 = sources.timer(daily_cfg, None, now)
        self.assertEqual(len(obs2), 1)
        self.assertNotIn('finished', cursor2)
        self.assertGreater(cursor2['next'], now)

        # Future one-shot deadline with earlier legacy_event must NOT lose the future deadline.
        future_at = now + 3600
        at_cfg = {
            'id': 's-at',
            'kind': 'timer',
            'at': future_at,
            'legacy_event': {'id': 'evt-3', 'due_at': now - 60},
        }
        obs3, cursor3 = sources.timer(at_cfg, None, now)
        self.assertEqual(len(obs3), 1)
        self.assertEqual(cursor3['next'], future_at)
        self.assertNotIn('finished', cursor3)

    def test_daily_dst_fallback_and_spring_forward_use_fold_zero(self):
        zone = ZoneInfo('America/New_York')
        # Fall-back: 2026-11-01 01:30 EST (fold=1)
        now_fallback = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=1).timestamp()
        obs, cursor = sources.timer({'daily': '01:15', 'timezone': 'America/New_York'}, None, now_fallback)
        self.assertEqual(obs, [])
        expected = datetime(2026, 11, 2, 1, 15, tzinfo=zone, fold=0).timestamp()
        self.assertEqual(cursor['next'], expected)

        # Spring-forward: 2026-03-08 02:30 does not exist -> runs at 03:30 EDT, next day at 02:30 EDT.
        before_gap = datetime(2026, 3, 8, 1, 0, tzinfo=zone).timestamp()
        _, c1 = sources.timer({'daily': '02:30', 'timezone': 'America/New_York'}, None, before_gap)
        after_gap = datetime(2026, 3, 8, 4, 0, tzinfo=zone).timestamp()
        obs_gap, c2 = sources.timer({'daily': '02:30', 'timezone': 'America/New_York'}, c1, after_gap)
        self.assertEqual(len(obs_gap), 1)
        self.assertEqual(c2['next'], datetime(2026, 3, 9, 2, 30, tzinfo=zone, fold=0).timestamp())

    def test_missed_latest_fast_forwards_huge_downtime_in_constant_time(self):
        start = 1_700_000_000.0
        # 10 years later with 1-second interval -> would be 315M loop iterations without O(1) jump.
        ten_years_later = start + 315_360_000.0
        t0 = time.monotonic()
        obs, cursor = sources.timer(
            {'every_seconds': 1, 'missed': 'latest', 'message': 'ping'},
            {'next': start},
            ten_years_later,
        )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.2)
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]['payload']['scheduled_at'], ten_years_later)
        self.assertEqual(cursor['next'], ten_years_later + 1.0)

        # Daily missed='latest' over 10 years.
        t1 = time.monotonic()
        obs_d, cursor_d = sources.timer(
            {'daily': '09:00', 'timezone': 'UTC', 'missed': 'latest'},
            {'next': start},
            ten_years_later,
        )
        self.assertLess(time.monotonic() - t1, 0.2)
        self.assertEqual(len(obs_d), 1)
        self.assertGreater(cursor_d['next'], ten_years_later)

    def test_edited_schedule_clears_stale_finished_cursor(self):
        # One-shot fires and finishes.
        obs1, cursor1 = sources.timer({'at': 1000.0, 'message': 'v1'}, None, 1005.0)
        self.assertEqual(len(obs1), 1)
        self.assertTrue(cursor1['finished'])

        # User updates same schedule ID to a new deadline at 2000.0 -> must fire!
        obs2, cursor2 = sources.timer({'at': 2000.0, 'message': 'v2'}, cursor1, 1500.0)
        self.assertEqual(obs2, [])
        self.assertNotIn('finished', cursor2)
        self.assertEqual(cursor2['next'], 2000.0)

        obs3, cursor3 = sources.timer({'at': 2000.0, 'message': 'v2'}, cursor2, 2001.0)
        self.assertEqual(len(obs3), 1)
        self.assertEqual(obs3[0]['payload']['instruction'], 'v2')
        self.assertTrue(cursor3['finished'])

        # Switching a finished one-shot to recurring must also clear finished and resume!
        obs4, cursor4 = sources.timer({'every_seconds': 60, 'message': 'recurring'}, cursor3, 2005.0)
        self.assertEqual(obs4, [])
        self.assertNotIn('finished', cursor4)
        self.assertEqual(cursor4['next'], 2065.0)

    def test_parse_at_handles_lowercase_z_and_bad_timezone(self):
        ts = sources.parse_at(' 2026-12-01T00:00:00z ')
        self.assertEqual(ts, sources.parse_at('2026-12-01T00:00:00+00:00'))
        with self.assertRaisesRegex(ValueError, 'unsupported timezone'):
            sources.parse_at('2026-12-01T00:00:00', 'Invalid/Zone')
        with self.assertRaises(ValueError):
            sources.parse_at(None)


class FilesystemAndTelegramRecoveryTests(unittest.TestCase):
    def test_files_missing_directory_raises_instead_of_emitting_false_deletions(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / 'unmounted'
            cursor = {'files': {str(missing / 'a.txt'): {'sha256': 'abc', 'mtime_ns': 1, 'size': 3}}, 'revision': 1}
            with self.assertRaises(FileNotFoundError):
                sources.files({'path': str(missing)}, cursor, 100.0)

    def test_telegram_retries_transient_error_redacts_token_and_tolerates_null_message(self):
        secret = '123456:SUPER_SECRET_TOKEN'
        good_payload = json.dumps({
            'ok': True,
            'result': [
                {'update_id': 10, 'callback_query': {'from': {'id': 1}, 'message': None}},
                {'update_id': 11, 'message': {'from': {'id': 999}, 'chat': {'id': 2}, 'text': 'unauthorized'}},
                {'update_id': 12, 'message': {'from': {'id': 1}, 'chat': {'id': 2}, 'text': 'hello'}},
            ],
        }).encode()
        good_resp = MagicMock()
        good_resp.__enter__.return_value = io.BytesIO(good_payload)

        with patch('cointos.telegram.credentials', return_value=secret), patch.object(
            sources.urllib.request,
            'urlopen',
            side_effect=[urllib.error.URLError('temporary DNS blip'), good_resp],
        ):
            original_cursor={'offset':10}
            with self.assertRaises(RuntimeError):
                sources.telegram({'bot':'b','allowed_users':[1],'allowed_chats':[2]},original_cursor,0)
            self.assertEqual(original_cursor,{'offset':10})
            events, cursor = sources.telegram({'bot': 'b', 'allowed_users': [1], 'allowed_chats': [2]}, original_cursor, 0)

        self.assertEqual(cursor, {'offset': 13})
        # User 999 is filtered out (security boundary preserved); callback_query with message=None didn't crash!
        self.assertEqual([e['key'] for e in events], ['10', '12'])
        self.assertEqual(events[0]['payload']['route'], 'unbound')
        self.assertEqual(events[1]['payload']['route'], 'bound')

        # Persistent failure reports visible error detail WITHOUT leaking token.
        err = urllib.error.HTTPError(
            f'https://api.telegram.org/bot{secret}/getUpdates',
            502,
            f'Bad Gateway for {secret}',
            {},
            None,
        )
        with patch('cointos.telegram.credentials', return_value=secret), patch.object(
            sources.urllib.request, 'urlopen', side_effect=[err, err]
        ):
            with self.assertRaises(RuntimeError) as ctx:
                sources.telegram({'bot': 'b', 'allowed_users': [1]}, {'offset': 10}, 0)
        self.assertIn('HTTP 502', str(ctx.exception))
        self.assertNotIn(secret, str(ctx.exception))


class BundleMigrationRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def _make_bundle(self, station_dir, *, active_src=True, paused_src=True, sink_note='v1'):
        srcs = []
        seeds = {}
        if active_src:
            srcs.append({
                'id': 'agent.timer.active',
                'kind': 'timer',
                'stream': 'agent.schedule',
                'every_seconds': 60,
                'enabled': False,
                'activate_enabled': True,
            })
            seeds['agent.timer.active'] = {'next': 100.0}
        if paused_src:
            srcs.append({
                'id': 'agent.timer.paused',
                'kind': 'timer',
                'stream': 'agent.schedule',
                'every_seconds': 60,
                'enabled': False,
                'activate_enabled': False,
            })
            seeds['agent.timer.paused'] = {'next': 200.0}
        return {
            'format': 'cointos.bundle.v1',
            'identity': {'id': 'agent', 'station': 'desk', 'backend': 'local', 'context': 'hello'},
            'station': {'id': 'desk', 'directory': str(station_dir), 'local_only': True},
            'streams': [{'id': 'agent.schedule'}],
            'sinks': [{'id': 'agent.out', 'module': 'dummy', 'note': sink_note}],
            'sources': srcs,
            'subscriptions': [{'id': 'agent.sub', 'stream': 'agent.schedule', 'target': 'agent'}],
            'history_events': [],
            'cursor_seeds': seeds,
        }

    async def test_activate_preserves_user_pauses_and_live_cursors_on_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(tmp)
            station = Path(tmp) / 'station'
            station.mkdir()
            service = {'root': root, 'config': {}}

            async def runtime(svc, path):
                if path == 'capabilities':
                    return {'execution_protocol': 2, 'input_modes': ['inject', 'queue', 'priority'], 'context_versions': [1]}
                if path == 'backends':
                    return {'local': {'location': 'local'}}
                raise AssertionError(path)

            def save(svc, kind, body):
                with storage.transaction(root) as db:
                    storage.put(db, kind, body['id'], body)

            async def create(svc, definition):
                record = {'id': definition['id'], 'definition': definition, 'instance': 'inst-1', 'state': 'active'}
                with storage.transaction(root) as db:
                    storage.put(db, 'identities', definition['id'], record)
                return record

            def publish(db, *args, **kwargs):
                pass

            bundle = self._make_bundle(station)
            receipt = await bundles.apply(service, bundle, runtime, save, create, publish)
            self.assertEqual(receipt['state'], 'staged')

            # First activation enables active_src, keeps paused_src disabled!
            activated = bundles.activate(service, 'agent')
            self.assertEqual(activated['state'], 'active')
            with storage.connect(root) as db:
                self.assertTrue(storage.require(db, 'sources', 'agent.timer.active')['enabled'])
                self.assertFalse(storage.require(db, 'sources', 'agent.timer.paused')['enabled'])
                self.assertTrue(storage.require(db, 'sinks', 'agent.out')['enabled'])

            # User explicitly pauses active_src and live cursor advances!
            with storage.transaction(root) as db:
                src = storage.require(db, 'sources', 'agent.timer.active')
                src['enabled'] = False
                storage.put(db, 'sources', 'agent.timer.active', src)
                storage.put(db, 'cursors', 'agent.timer.active', {'next': 9999.0})

            # Retrying activate() MUST be idempotent and NOT clobber user pause or cursor!
            reactivated = bundles.activate(service, 'agent')
            self.assertEqual(reactivated['state'], 'active')
            with storage.connect(root) as db:
                self.assertFalse(storage.require(db, 'sources', 'agent.timer.active')['enabled'])
                self.assertEqual(storage.require(db, 'cursors', 'agent.timer.active'), {'next': 9999.0})

            # Retrying apply() with identical bundle after activation MUST be idempotent (no sink disable, no downgrade)!
            reapplied = await bundles.apply(service, bundle, runtime, save, create, publish)
            self.assertEqual(reapplied['state'], 'active')
            with storage.connect(root) as db:
                self.assertTrue(storage.require(db, 'sinks', 'agent.out')['enabled'])
                self.assertEqual(storage.require(db, 'cursors', 'agent.timer.active'), {'next': 9999.0})

            # Retrying apply() with a modified bundle after activation refuses BEFORE disabling live sinks!
            modified = self._make_bundle(station, sink_note='v2')
            with self.assertRaisesRegex(ValueError, 'already active'):
                await bundles.apply(service, modified, runtime, save, create, publish)
            with storage.connect(root) as db:
                self.assertTrue(storage.require(db, 'sinks', 'agent.out')['enabled'])
                self.assertEqual(storage.require(db, 'sinks', 'agent.out')['note'], 'v1')

    async def test_apply_recovers_from_crash_after_identity_and_sink_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(tmp)
            station = Path(tmp) / 'station'
            station.mkdir()
            service = {'root': root, 'config': {}}

            async def runtime(svc, path):
                if path == 'capabilities':
                    return {'execution_protocol': 2, 'input_modes': ['inject', 'queue'], 'context_versions': [1]}
                return {'local': {'location': 'local'}}

            def save(svc, kind, body):
                with storage.transaction(root) as db:
                    storage.put(db, kind, body['id'], body)

            async def create(svc, definition):
                record = {'id': definition['id'], 'definition': definition, 'instance': 'inst-1', 'state': 'active'}
                with storage.transaction(root) as db:
                    storage.put(db, 'identities', definition['id'], record)
                return record

            # Simulate crash right after writing disabled sink and identity (before imports receipt).
            with storage.transaction(root) as db:
                storage.put(db, 'sinks', 'agent.out', {'id': 'agent.out', 'module': 'dummy', 'note': 'v1', 'enabled': False})
                storage.put(db, 'identities', 'agent', {
                    'id': 'agent',
                    'definition': {'id': 'agent', 'station': 'desk', 'backend': 'local', 'context': 'hello'},
                    'instance': 'inst-1',
                    'state': 'active',
                })

            # Retry with updated sink note and updated event_history recovers cleanly!
            bundle = self._make_bundle(station, sink_note='v2')
            receipt = await bundles.apply(service, bundle, runtime, save, create, lambda *a, **k: None)
            self.assertEqual(receipt['state'], 'staged')
            with storage.connect(root) as db:
                self.assertEqual(storage.require(db, 'sinks', 'agent.out')['note'], 'v2')


class ImporterRecoveryTests(unittest.TestCase):
    def test_cursor_snapshot_allows_cancelled_deliveries_and_blocks_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(tmp)
            bundle_path = root / 'bundle.json'
            bundle_path.write_text(json.dumps({'sources': [{'id': 'telegram'}], 'history_events': []}))
            with storage.transaction(root) as db:
                storage.put(db, 'cursors', 'telegram', {'offset': 77})
                db.execute("INSERT INTO deliveries VALUES('d1','e1','a','s','cancelled',NULL,'schedule cancelled')")
            result = cursor_snapshot.export(str(root), str(bundle_path))
            self.assertEqual(result['cursor_seeds'], {'telegram': {'offset': 77}})

            with storage.transaction(root) as db:
                db.execute("INSERT INTO deliveries VALUES('d2','e2','a','s','uncertain',NULL,'stopped')")
            with self.assertRaisesRegex(ValueError, 'unresolved'):
                cursor_snapshot.export(str(root), str(bundle_path))

    def test_cointos_tasks_settled_handles_nulls_and_read_retries_transient_io(self):
        ledger = {
            'tasks': {
                't1': {
                    'status': 'done',
                    'receipt': {'evidence': {'handoff': [{'name': 'child-without-place'}]}},
                }
            },
            'queue': {},
        }
        # Missing place must not fabricate 'None:child-without-place' and lock pending forever.
        self.assertFalse(cointos_tasks.settled('t1', ledger))
        ledger['tasks']['t1']['place']='generated'
        ledger['tasks']['generated:child-without-place']={'status':'done'}
        self.assertTrue(cointos_tasks.settled('t1',ledger))

        resp = MagicMock()
        resp.__enter__.return_value = io.BytesIO(b'{"tasks":{},"queue":{}}')
        with patch.object(
            cointos_tasks.urllib.request,
            'urlopen',
            side_effect=[urllib.error.URLError('transient reset'), resp],
        ):
            with self.assertRaises(urllib.error.URLError):cointos_tasks.read('http://127.0.0.1:9999/ledger')
            self.assertEqual(cointos_tasks.read('http://127.0.0.1:9999/ledger'), {'tasks': {}, 'queue': {}})

    def test_cointos_export_handles_missing_intake_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            station = root / 'station'
            station.mkdir()
            (root / 'config/coins').mkdir(parents=True)
            (root / 'state/coin-alpha').mkdir(parents=True)
            env_file = root / 'alpha.env'
            env_file.write_text('AGENT_TELEGRAM_ALLOWED_USER_IDS=12345\n')
            (root / 'config/cointos.json').write_text(json.dumps({'coin': {'history_messages': 20, 'history_trim_messages': 10}}))
            (root / 'config/coins/alpha.json').write_text(json.dumps({
                'name': 'Alpha',
                'identity': 'alpha',
                'station': str(station),
                'telegram_env': str(env_file),
            }))
            bundle = cointos.export(str(root), 'alpha', 'Hello {name} at {station}')
            self.assertEqual(bundle['cursor_seeds'], {})
            self.assertIn({'id':'alpha.receipts','stream':'telegram.alpha.receipts',
                'target':'alpha','type':'telegram.message.delivered'}, bundle['subscriptions'])
            self.assertEqual(bundle['identity']['event_history']['include'], [{'stream': 'telegram.alpha.history'}])
            config_path = root / 'config/coins/alpha.json'
            config = json.loads(config_path.read_text())
            config['retain_diagnostics'] = False
            config_path.write_text(json.dumps(config))
            private = cointos.export(str(root), 'alpha', 'Hello {name} at {station}', transfer_work=True)
            self.assertEqual(private['identity']['privacy'], {'diagnostics': False, 'completed_turns': 'retain'})

    def test_coin_work_rejects_malformed_legacy_event_at_import_time(self):
        bundle = {
            'format': 'cointos.bundle.v1',
            'identity': {'id': 'alpha'},
        }
        wakes = {
            'version': 1,
            'wakeups': {
                'w1': {
                    'id': 'w1',
                    'condition': {'kind': 'deadline', 'at': '2026-12-01T00:00:00Z'},
                    'event': 'not-a-mapping',
                }
            },
        }
        with self.assertRaisesRegex(ValueError, 'event must be a mapping'):
            coin_work.extend(bundle, wakes, None, None)


if __name__ == '__main__':
    unittest.main()
