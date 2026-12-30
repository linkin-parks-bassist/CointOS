"""Fast contract tests for task-aware model routing during ephemeral spawn resolution."""
import os
import unittest
from unittest.mock import patch

from cointos import spawning, service
from cointos_router import ResourceSnapshot, from_telemetry, route as real_route


LOCAL_QFN = 'local-qfn'
LOCAL_ALT = 'local-alt'
HOSTED_FAST = 'opencode/deepseek-v4.1-flash'
HOSTED_SMART = 'github-copilot/claude-sonnet-5.5'

BACKENDS = {
    LOCAL_QFN: {'location': 'local', 'model': 'QFN', 'default': True},
    LOCAL_ALT: {'location': 'local', 'model': 'local-alt'},
    HOSTED_FAST: {
        'location': 'hosted', 'provider': 'opencode', 'model': 'deepseek-v4.1-flash',
    },
    HOSTED_SMART: {
        'location': 'hosted', 'provider': 'github-copilot', 'model': 'claude-sonnet-5.5',
    },
}


def parent(station='desk', backend=None, **extra):
    return {'id': 'parent', 'station': station, 'backend': backend, 'definition': {}, **extra}


def stations(directory=None, **extra):
    station = {'id': 'desk', 'tools': ['*']}
    if directory is not None:
        station['directory'] = directory
    station.update(extra)
    return {'desk': station}


def work_directory():
    return os.path.expanduser(os.path.join('~', 'Work', 'project'))


def personal_directory():
    return os.path.expanduser(os.path.join('~', 'Personal', 'project'))


class ModelRouting(unittest.TestCase):
    def resolve(self, **options):
        return spawning.resolve({}, parent(), stations(), BACKENDS, **options)

    def test_omitted_and_auto_backend_route_through_cointos_router(self):
        calls = []

        def spy(*args, **kwargs):
            calls.append((args, kwargs))
            return real_route(*args, **kwargs)

        with patch.object(spawning, 'route_model', side_effect=spy):
            omitted = self.resolve(text='Summarize these generated notes')
            automatic = spawning.resolve(
                {}, parent(), stations(), BACKENDS, backend='auto',
                text='Summarize these generated notes',
            )

        self.assertEqual(len(calls), 2)
        self.assertEqual(omitted['backend'], LOCAL_QFN)
        self.assertEqual(automatic['backend'], LOCAL_QFN)
        self.assertEqual(omitted['routing_decision']['backend'], LOCAL_QFN)
        self.assertEqual(automatic['routing_decision']['profile']['purpose'], 'general')
        self.assertEqual(calls[0][1]['station']['id'], 'desk')
        self.assertEqual(calls[0][1]['allowed_providers'], {'local'})
        self.assertFalse(calls[0][1]['compaction'])
        self.assertFalse(automatic['compaction'])

    def test_work_directory_excludes_unlisted_hosted_providers(self):
        result = spawning.resolve(
            {}, parent(), stations(directory=work_directory()), BACKENDS,
            backend='hosted_smart', configuration={'routing': {'needs_intelligence': True}},
        )
        self.assertEqual(result['backend'], HOSTED_SMART)
        self.assertIn(HOSTED_FAST, result['routing_decision']['candidates_excluded'])
        self.assertNotIn(HOSTED_SMART, result['routing_decision']['candidates_excluded'])

    def test_personal_directory_keeps_inference_local(self):
        result = spawning.resolve(
            {}, parent(), stations(directory=personal_directory()), BACKENDS,
            configuration={'routing': {'needs_intelligence': True}},
        )
        self.assertEqual(result['backend'], LOCAL_QFN)
        excluded = result['routing_decision']['candidates_excluded']
        self.assertIn(HOSTED_FAST, excluded)
        self.assertIn(HOSTED_SMART, excluded)

    def test_allowed_providers_intersect_station_and_parent(self):
        station_limited = spawning.resolve(
            {}, parent(), stations(allowed_providers=['local', 'opencode']), BACKENDS,
            backend='hosted_fast', configuration={'routing': {'needs_intelligence': True}},
        )
        self.assertEqual(station_limited['backend'], HOSTED_FAST)

        parent_limited = spawning.resolve(
            {}, parent(allowed_providers=['local', 'github-copilot']),
            stations(allowed_providers=['local', 'opencode']), BACKENDS,
            configuration={'routing': {'needs_intelligence': True}},
        )
        self.assertEqual(parent_limited['backend'], LOCAL_QFN)
        excluded = parent_limited['routing_decision']['candidates_excluded']
        self.assertIn(HOSTED_FAST, excluded)
        self.assertIn(HOSTED_SMART, excluded)

    def test_gpu_contention_keeps_implicit_spawn_local(self):
        resources = from_telemetry({
            'generation': {'running': 8, 'queued': 4},
            'memory': {},
            'instances': {},
        })
        result = self.resolve(text='Summarize these generated notes', resources=resources)
        self.assertEqual(result['backend'], LOCAL_QFN)
        self.assertEqual(result['routing_decision']['tier'], 'local')
        self.assertEqual(result['backend_fallbacks'], [LOCAL_ALT])

    def test_resident_qfn_excludes_competing_local_model(self):
        resources = from_telemetry({
            'generation': {},
            'memory': {'models': [{'id': 'qfn', 'weights_bytes': 8 * 1024 ** 3}]},
            'instances': {},
        })
        result = self.resolve(text='Summarize these generated notes', resources=resources)
        self.assertEqual(result['backend'], LOCAL_QFN)
        self.assertIn(LOCAL_ALT, result['routing_decision']['candidates_excluded'])
        self.assertIn('resident', result['routing_decision']['candidates_excluded'][LOCAL_ALT])

    def test_hints_prefer_local_keep_work_on_local_inference(self):
        result = self.resolve(
            text='Urgent complex architecture review',
            configuration={'routing': {'prefer_local': True}},
        )
        self.assertEqual(result['backend'], LOCAL_QFN)
        decision = result['routing_decision']
        self.assertEqual(decision['tier'], 'local')
        self.assertTrue(decision['profile']['prefer_local'])

    def test_explicit_backend_prefers_first_attempt_and_keeps_validation(self):
        calls = []
        with patch.object(spawning, 'route_model', side_effect=lambda *a, **k: calls.append((a, k))):
            result = spawning.resolve(
                {}, parent(), stations(directory=work_directory()), BACKENDS,
                backend=HOSTED_SMART, text='Complex architecture reasoning',
                configuration={'routing': {'needs_intelligence': True}},
            )
        self.assertEqual(result['backend'], HOSTED_SMART)
        self.assertNotIn('routing_decision', result)
        self.assertEqual(calls, [])
        self.assertIsInstance(result['backend_fallbacks'], list)
        self.assertNotIn(HOSTED_SMART, result['backend_fallbacks'])

        with self.assertRaisesRegex(ValueError, 'unknown backend'):
            self.resolve(backend='ghost')
        with self.assertRaisesRegex(ValueError, 'cannot be sent to backend'):
            spawning.resolve(
                {}, parent(local_only=True), stations(), BACKENDS, backend=HOSTED_SMART,
            )
        with self.assertRaisesRegex(ValueError, 'restricted to ~/Work'):
            self.resolve(backend=HOSTED_SMART)
        with self.assertRaisesRegex(ValueError, 'only local agents may disable compaction'):
            spawning.resolve({}, parent(), stations(directory=work_directory()), BACKENDS,
                             backend=HOSTED_SMART, configuration={'compaction': False})
        self.assertTrue(spawning.resolve({}, parent(), stations(directory=work_directory()), BACKENDS,
                                         backend=HOSTED_SMART)['compaction'])
        local = self.resolve(backend=LOCAL_QFN, configuration={'compaction': False})
        self.assertEqual(local['backend'], LOCAL_QFN)
        self.assertFalse(local['compaction'])

    def test_provider_directory_restriction_is_distinct_from_transient_validation(self):
        # Delivery retry loops must be able to tell a station directory that
        # forbids the backend forever from a validation error that can clear on
        # retry, so the restriction uses its own ValueError subclass.
        from cointos_router import policy

        with self.assertRaises(policy.ProviderDirectoryRestriction):
            self.resolve(backend=HOSTED_SMART)
        self.assertTrue(issubclass(policy.ProviderDirectoryRestriction, ValueError))

    def test_default_local_backend_validation_and_stale_fallthrough(self):
        with self.assertRaisesRegex(ValueError, 'default_local_backend'):
            spawning.resolve(
                {'default_local_backend': HOSTED_SMART}, parent(), stations(), BACKENDS,
            )
        with self.assertRaisesRegex(ValueError, 'default_local_backend'):
            spawning.resolve(
                {}, parent(definition={'default_local_backend': HOSTED_SMART}),
                stations(), BACKENDS,
            )

        selected = spawning.resolve(
            {'default_local_backend': LOCAL_ALT}, parent(), stations(), BACKENDS,
        )
        self.assertEqual(selected['backend'], LOCAL_ALT)

        stale = spawning.resolve(
            {'default_local_backend': 'removed-local'}, parent(backend=LOCAL_ALT),
            stations(), BACKENDS,
        )
        self.assertEqual(stale['backend'], LOCAL_ALT)

    def test_top_level_routing_hint_is_merged_into_configuration(self):
        merged = service._spawn_configuration({
            'configuration': {'compaction': True},
            'routing': {'purpose': 'build', 'prefer_local': True},
        })
        self.assertEqual(merged['routing'], {'purpose': 'build', 'prefer_local': True})
        self.assertTrue(merged['compaction'])
        self.assertIsNone(service._spawn_configuration({'configuration': None}))
        with self.assertRaisesRegex(ValueError, 'routing must be an object'):
            self.resolve(configuration={'routing': 'local'})


class ResourceSnapshotContract(unittest.TestCase):
    def test_from_telemetry_maps_cached_dashboard_fields(self):
        snapshot = {
            'memory': {
                'models': [{'id': 'qfn', 'weights_bytes': 8}],
                'headroom_bytes': 1024,
                'server_used_bytes': 2048,
                'server_limit_bytes': 4096,
            },
            'generation': {'running': 2, 'queued': 3, 'live_ewma_tps': 12.5},
            'instances': {'a': {'active': True}, 'b': {'active': False}},
        }
        resources = from_telemetry(snapshot)
        self.assertIsInstance(resources, ResourceSnapshot)
        self.assertEqual(resources.resident_models, [{'id': 'qfn', 'weights_bytes': 8}])
        self.assertEqual((resources.local_running, resources.local_queued), (2, 3))
        self.assertEqual(resources.local_active_instances, 1)
        self.assertEqual(resources.live_ewma_tps, 12.5)


if __name__ == '__main__':
    unittest.main()

class HostedSelector(unittest.TestCase):
    def test_hosted_default_resolves_for_requested_station(self):
        models = {
            'local': {'location': 'local', 'model': 'local'},
            'copilot': {'location': 'hosted', 'provider': 'github-copilot', 'model': 'claude-sonnet-5.5'},
            'openai': {'location': 'hosted', 'provider': 'openai', 'model': 'gpt-6.1-sol'},
        }
        config = {'router': {'hosted_providers': ['openai', 'github-copilot'], 'standard_models': {
            'openai': {'model': 'gpt-6.1-sol'}, 'github-copilot': {'model': 'claude-sonnet-5.5'}}}}
        station_map = {name: {'id': name, 'directory': directory, 'tools': ['*']}
                       for name, directory in [('desk', '/tmp/cointos-routing'),
                                               ('work', work_directory()), ('personal', personal_directory())]}
        owner = parent()
        owner['definition']['spawn_stations'] = ['work', 'personal']
        for station_id, expected, provider in [('desk', 'openai', 'openai'),
                                               ('work', 'copilot', 'github-copilot'),
                                               ('personal', 'local', 'local')]:
            with self.subTest(station=station_id):
                result = spawning.resolve(config, owner, station_map, models,
                                          backend='hosted_default', station_id=station_id)
                self.assertEqual(result['backend'], expected)
                self.assertEqual(result['routing_decision']['provider'], provider)
                self.assertEqual(result['routing_decision']['model'], models[expected]['model'])
