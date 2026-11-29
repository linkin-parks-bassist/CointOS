import builtins
import copy
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from agent_events import bundles, service, sources
from agent_events.importers import coin_work


def _base_bundle(station_dir='/tmp/generated-station'):
    return {
        'format': 'agent-events.bundle.v1',
        'identity': {
            'id': 'synth-agent',
            'name': 'Synthetic Agent',
            'station': 'synth-agent',
            'backend': 'local-fixture',
            'tool_providers': [],
            'context': 'Generated test instructions.',
            'event_history': {
                'max_events': 20,
                'trim_events': 10,
                'include': [
                    {'stream': 'telegram.synth-agent.history'},
                    {'stream': 'agent.schedule.synth-agent'},
                ],
            },
        },
        'station': {
            'id': 'synth-agent',
            'directory': station_dir,
            'local_only': True,
            'tools': ['read'],
        },
        'tool_providers': {},
        'streams': [
            {'id': 'telegram.synth-agent.history'},
            {'id': 'telegram.synth-agent.inbox'},
            {'id': 'telegram.synth-agent.receipts'},
        ],
        'sources': [
            {
                'id': 'synth-agent.telegram',
                'kind': 'telegram',
                'stream': 'telegram.synth-agent.inbox',
                'enabled': False,
            }
        ],
        'sinks': [],
        'subscriptions': [
            {
                'id': 'synth-agent.inbox',
                'stream': 'telegram.synth-agent.inbox',
                'target': 'synth-agent',
                'equals': {'payload.route': 'bound'},
            }
        ],
        'history_events': [],
        'cursor_seeds': {'synth-agent.telegram': {'offset': 42}},
        'provenance': {'adapter': 'synthetic-fixture'},
    }


class CoinWorkImporterTests(unittest.TestCase):
    def test_pure_deepcopy_no_io_and_no_stdout(self):
        bundle = _base_bundle()
        wake_registry = {
            'version': 1,
            'wakeups': {
                'w-deadline-1': {
                    'id': 'w-deadline-1',
                    'user': 1001,
                    'chat': 2002,
                    'message': 'Generated deadline reminder text',
                    'condition': {'kind': 'deadline', 'at': '2026-12-01T10:30:00+00:00'},
                    'created_at': '2026-11-25T08:00:00Z',
                }
            },
        }
        retained = {
            'requests': {
                'req-1': {
                    'id': 'req-1',
                    'user': 1001,
                    'chat': 2002,
                    'instruction': 'Generated standing obligation text',
                    'created_at': '2026-11-25T08:01:00Z',
                }
            }
        }
        followups = {
            'items': {
                'fup-1': {
                    'user': 1001,
                    'chat': 2002,
                    'task': 'task-alpha-01',
                    'description': 'Generated followup description',
                    'created_at': '2026-11-25T08:02:00Z',
                }
            }
        }

        snap_bundle = copy.deepcopy(bundle)
        snap_wakes = copy.deepcopy(wake_registry)
        snap_req = copy.deepcopy(retained)
        snap_fup = copy.deepcopy(followups)

        stdout = io.StringIO()
        with redirect_stdout(stdout), patch.object(builtins, 'open', side_effect=AssertionError('no file reads')):
            result = coin_work.extend(bundle, wake_registry, retained, followups)

        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(bundle, snap_bundle)
        self.assertEqual(wake_registry, snap_wakes)
        self.assertEqual(retained, snap_req)
        self.assertEqual(followups, snap_fup)

        # Mutating returned bundle does not affect inputs.
        result['sources'].append({'id': 'mutated'})
        result['obligations'][0]['instruction'] = 'changed'
        result['task_watches'][0]['description'] = 'changed'
        self.assertEqual(bundle, snap_bundle)
        self.assertEqual(retained, snap_req)
        self.assertEqual(followups, snap_fup)

    def test_wakeups_deadline_schedule_paused_pending_event_and_agent_dispatch(self):
        bundle = _base_bundle()
        wake_registry = {
            'version': 1,
            'wakeups': {
                'wk-deadline-active': {
                    'id': 'wk-deadline-active',
                    'user': 101,
                    'chat': 201,
                    'message': 'Exact deadline reminder: check synthetic report #7',
                    'condition': {'kind': 'deadline', 'at': '2026-12-01T12:00:00Z'},
                    'created_at': '2026-11-20T09:00:00Z',
                    'runs': 0,
                },
                'wk-schedule-paused-pending': {
                    'id': 'wk-schedule-paused-pending',
                    'user': 101,
                    'chat': 201,
                    'message': 'Exact paused recurring reminder: weekly digest',
                    'condition': {
                        'kind': 'schedule',
                        'cron': '15 9 * * 1',
                        'timezone': 'UTC',
                    },
                    'created_at': '2026-11-01T09:00:00Z',
                    'paused': True,
                    'cursor': '2026-11-23T09:15:00Z',
                    'runs': 3,
                    'last_run': '2026-11-16T09:15:00Z',
                    'event': {'id': 'legacy-evt-9', 'due_at': '2026-11-23T09:15:00Z'},
                },
                'wk-agent-dispatch': {
                    'id': 'wk-agent-dispatch',
                    'user': 101,
                    'chat': 201,
                    'message': 'Dispatch trigger note',
                    'condition': {
                        'kind': 'schedule',
                        'cron': '0 6 * * *',
                        'timezone': 'America/New_York',
                    },
                    'created_at': '2026-11-10T06:00:00Z',
                    'cursor': '2026-11-25T06:00:00-05:00',
                    'agent': {
                        'brief': 'Exact original agent brief: summarize generated metrics.',
                        'tools': ['read', 'grep'],
                        'model': 'local-fixture',
                    },
                },
                'wk-schedule-no-cursor': {
                    'id': 'wk-schedule-no-cursor',
                    'user': 101,
                    'chat': 201,
                    'message': 'Recurring without prior cursor',
                    'condition': {
                        'kind': 'schedule',
                        'cron': '30 14 * * 1-5',
                        'timezone': 'UTC',
                    },
                    'created_at': '2026-11-24T10:00:00Z',
                },
            },
        }

        result = coin_work.extend(bundle, wake_registry, None, None)

        # Schedule stream added once.
        stream_ids = [s['id'] for s in result['streams']]
        self.assertEqual(stream_ids.count('agent.schedule.synth-agent'), 1)

        # Four timer sources added alongside existing telegram source.
        timers = [s for s in result['sources'] if s['kind'] == 'timer']
        self.assertEqual(len(timers), 4)
        by_legacy = {s['provenance']['legacy_id']: s for s in timers}
        subs_by_pub = {
            sub['equals']['publisher']: sub
            for sub in result['subscriptions']
            if sub['stream'] == 'agent.schedule.synth-agent'
        }

        # Every timer source is staged disabled with missed='latest' and no content in IDs.
        for legacy_id, src in by_legacy.items():
            self.assertFalse(src['enabled'])
            self.assertEqual(src['missed'], 'latest')
            self.assertEqual(src['stream'], 'agent.schedule.synth-agent')
            self.assertNotIn(legacy_id, src['id'])
            self.assertNotIn('Exact', src['id'])
            self.assertNotIn('brief', src['id'])

        # 1. Active deadline wakeup.
        deadline = by_legacy['wk-deadline-active']
        self.assertTrue(deadline['activate_enabled'])
        self.assertEqual(deadline['at'], '2026-12-01T12:00:00Z')
        self.assertEqual(deadline['message'], 'Exact deadline reminder: check synthetic report #7')
        self.assertNotIn('legacy_event', deadline)
        self.assertEqual(
            result['cursor_seeds'][deadline['id']],
            {'next': sources.parse_at('2026-12-01T12:00:00Z')},
        )
        deadline_sub = subs_by_pub['source:' + deadline['id']]
        self.assertEqual(deadline_sub['target'], 'synth-agent')
        self.assertNotIn('action', deadline_sub)
        self.assertNotIn('job', deadline_sub)

        # 2. Paused schedule with pending event and recurring cursor.
        paused = by_legacy['wk-schedule-paused-pending']
        self.assertFalse(paused['activate_enabled'])
        self.assertEqual(paused['cron'], '15 9 * * 1')
        self.assertEqual(paused['timezone'], 'UTC')
        self.assertEqual(paused['message'], 'Exact paused recurring reminder: weekly digest')
        self.assertEqual(paused['legacy_event'], {'id': 'legacy-evt-9', 'due_at': '2026-11-23T09:15:00Z'})
        self.assertEqual(paused['provenance']['runs'], 3)
        self.assertEqual(paused['provenance']['last_run'], '2026-11-16T09:15:00Z')
        self.assertTrue(paused['provenance']['paused'])
        self.assertEqual(
            result['cursor_seeds'][paused['id']],
            {'next': sources.parse_at('2026-11-23T09:15:00Z', 'UTC')},
        )

        # 3. Agent-dispatch wakeup.
        dispatch = by_legacy['wk-agent-dispatch']
        self.assertTrue(dispatch['activate_enabled'])
        self.assertEqual(dispatch['cron'], '0 6 * * *')
        self.assertEqual(dispatch['timezone'], 'America/New_York')
        self.assertEqual(
            result['cursor_seeds'][dispatch['id']],
            {'next': sources.parse_at('2026-11-25T06:00:00-05:00', 'America/New_York')},
        )
        dispatch_sub = subs_by_pub['source:' + dispatch['id']]
        self.assertEqual(dispatch_sub['target'], 'synth-agent')
        self.assertEqual(dispatch_sub['action'], 'spawn')
        self.assertEqual(
            dispatch_sub['job'],
            {
                'brief': 'Exact original agent brief: summarize generated metrics.',
                'tools': ['read', 'grep'],
                'model': 'local-fixture',
            },
        )

        # 4. Recurring wakeup without existing cursor has no cursor_seed.
        no_cursor = by_legacy['wk-schedule-no-cursor']
        self.assertNotIn(no_cursor['id'], result['cursor_seeds'])

        # Subscriptions isolate publishers cleanly via service.matches.
        event_from_dispatch = {
            'stream': 'agent.schedule.synth-agent',
            'type': 'timer.due',
            'publisher': 'source:' + dispatch['id'],
            'payload': {},
        }
        matched = [sub for sub in result['subscriptions'] if service.matches(sub, event_from_dispatch)]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]['id'], dispatch_sub['id'])

    def test_deterministic_ids_across_repeated_calls(self):
        bundle = _base_bundle()
        wakes = {
            'version': 1,
            'wakeups': {
                'legacy-alpha': {
                    'id': 'legacy-alpha',
                    'user': 1,
                    'chat': 2,
                    'message': 'Synthetic text',
                    'condition': {'kind': 'deadline', 'at': '2026-12-01T00:00:00Z'},
                    'created_at': '2026-11-25T00:00:00Z',
                }
            },
        }
        reqs = {
            'requests': {
                'req-alpha': {
                    'id': 'req-alpha',
                    'user': 1,
                    'chat': 2,
                    'instruction': 'Keep synthetic invariant',
                    'created_at': '2026-11-25T00:00:00Z',
                }
            }
        }
        fups = {
            'items': {
                'fup-alpha': {
                    'user': 1,
                    'chat': 2,
                    'task': 'job-99',
                    'description': 'Watch synthetic job',
                    'created_at': '2026-11-25T00:00:00Z',
                }
            }
        }
        first = coin_work.extend(bundle, wakes, reqs, fups)
        second = coin_work.extend(bundle, wakes, reqs, fups)
        self.assertEqual(first, second)

    def test_retained_requests_and_followups_mapping_without_execution_inference(self):
        bundle = _base_bundle()
        retained = {
            'requests': {
                'r-01': {
                    'id': 'r-01',
                    'user': 55,
                    'chat': 66,
                    'instruction': 'Always include synthetic checksum in summaries.',
                    'created_at': '2026-11-20T10:00:00Z',
                }
            }
        }
        followups = {
            'items': {
                'k-01': {
                    'user': 55,
                    'chat': 66,
                    'task': 'synth-task-404',
                    'description': 'Check synthetic batch result when ready.',
                    'created_at': '2026-11-21T11:00:00Z',
                }
            }
        }

        result = coin_work.extend(bundle, None, retained, followups)

        # Obligations mapped with deterministic ID, preserved fields, and active state.
        self.assertEqual(len(result['obligations']), 1)
        ob = result['obligations'][0]
        self.assertTrue(ob['id'].startswith('obligation.synth-agent.coin-'))
        self.assertNotIn('checksum', ob['id'])
        self.assertEqual(ob['legacy_id'], 'r-01')
        self.assertEqual(ob['user'], 55)
        self.assertEqual(ob['chat'], 66)
        self.assertEqual(ob['instruction'], 'Always include synthetic checksum in summaries.')
        self.assertEqual(ob['created_at'], '2026-11-20T10:00:00Z')
        self.assertEqual(ob['state'], 'active')

        # Followups mapped to task_watches with preserved fields and no execution inference.
        self.assertEqual(len(result['task_watches']), 1)
        watch = result['task_watches'][0]
        self.assertTrue(watch['id'].startswith('watch.synth-agent.coin-'))
        self.assertNotIn('batch', watch['id'])
        self.assertEqual(watch['legacy_key'], 'k-01')
        self.assertEqual(watch['user'], 55)
        self.assertEqual(watch['chat'], 66)
        self.assertEqual(watch['task'], 'synth-task-404')
        self.assertEqual(watch['description'], 'Check synthetic batch result when ready.')
        self.assertEqual(watch['created_at'], '2026-11-21T11:00:00Z')
        for inferred_key in ('state', 'status', 'running', 'completed', 'action'):
            self.assertNotIn(inferred_key, watch)

        # No spurious sources or subscriptions created for obligations/followups.
        self.assertEqual(len(result['sources']), len(bundle['sources']))
        self.assertEqual(len(result['subscriptions']), len(bundle['subscriptions']))

    def test_refuses_unsupported_condition_kinds_and_invalid_schemas(self):
        bundle = _base_bundle()

        for bad_condition in (
            {'kind': 'interval', 'every_seconds': 60},
            {'kind': 'event', 'stream': 'custom'},
            {'at': '2026-12-01T00:00:00Z'},
        ):
            wakes = {
                'version': 1,
                'wakeups': {
                    'bad-1': {
                        'id': 'bad-1',
                        'user': 1,
                        'chat': 2,
                        'message': 'Never drop me',
                        'condition': bad_condition,
                        'created_at': '2026-11-25T00:00:00Z',
                    }
                },
            }
            with self.assertRaisesRegex(ValueError, 'unsupported wakeup condition kind'):
                coin_work.extend(bundle, wakes, None, None)

        # Unsupported registry version refused.
        with self.assertRaisesRegex(ValueError, 'unsupported wake_registry version'):
            coin_work.extend(bundle, {'version': 2, 'wakeups': {}}, None, None)

        # Invalid cron expression refused.
        bad_cron = {
            'version': 1,
            'wakeups': {
                'bad-cron': {
                    'id': 'bad-cron',
                    'user': 1,
                    'chat': 2,
                    'message': 'Bad cron',
                    'condition': {'kind': 'schedule', 'cron': '* * *', 'timezone': 'UTC'},
                    'created_at': '2026-11-25T00:00:00Z',
                }
            },
        }
        with self.assertRaises(ValueError):
            coin_work.extend(bundle, bad_cron, None, None)

        # Invalid timezone refused.
        bad_tz = {
            'version': 1,
            'wakeups': {
                'bad-tz': {
                    'id': 'bad-tz',
                    'user': 1,
                    'chat': 2,
                    'message': 'Bad tz',
                    'condition': {'kind': 'schedule', 'cron': '0 9 * * *', 'timezone': 'Nowhere/Invalid'},
                    'created_at': '2026-11-25T00:00:00Z',
                }
            },
        }
        with self.assertRaisesRegex(ValueError, 'unsupported timezone'):
            coin_work.extend(bundle, bad_tz, None, None)

    def test_extended_bundle_passes_bundle_validate_and_deadline_timer_poll(self):
        with tempfile.TemporaryDirectory() as station_dir:
            bundle = _base_bundle(station_dir=station_dir)
            wakes = {
                'version': 1,
                'wakeups': {
                    'wk-1': {
                        'id': 'wk-1',
                        'user': 1,
                        'chat': 2,
                        'message': 'Generated one-shot reminder',
                        'condition': {'kind': 'deadline', 'at': '2026-12-01T00:00:00Z'},
                        'created_at': '2026-11-25T00:00:00Z',
                    },
                    'wk-2': {
                        'id': 'wk-2',
                        'user': 1,
                        'chat': 2,
                        'message': 'Generated scheduled dispatch',
                        'condition': {'kind': 'schedule', 'cron': '0 8 * * *', 'timezone': 'UTC'},
                        'created_at': '2026-11-25T00:00:00Z',
                        'cursor': '2026-11-26T08:00:00Z',
                        'agent': {'brief': 'Generated brief'},
                    },
                },
            }
            extended = coin_work.extend(bundle, wakes, {'requests': {}}, {'items': {}})
            validated = bundles.validate(extended, {}, {'local-fixture': {'location': 'local'}})
            self.assertTrue(validated['ready'])
            self.assertEqual(len(validated['sources']), 3)

            # Deadline source + cursor_seed works directly with sources.timer.
            deadline_src = next(s for s in extended['sources'] if s.get('at'))
            seed = extended['cursor_seeds'][deadline_src['id']]
            due_ts = seed['next']
            obs_before, cur_before = sources.timer(deadline_src, seed, due_ts - 1)
            self.assertEqual(obs_before, [])
            self.assertEqual(cur_before, seed)
            obs_after, cur_after = sources.timer(deadline_src, seed, due_ts + 5)
            self.assertEqual(len(obs_after), 1)
            self.assertEqual(obs_after[0]['payload']['instruction'], 'Generated one-shot reminder')
            self.assertTrue(cur_after['finished'])


if __name__ == '__main__':
    unittest.main()
