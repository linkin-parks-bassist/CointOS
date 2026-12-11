"""Opaque prefix snapshots work for KV and recurrent engines alike."""
import tempfile
import unittest
from unittest.mock import patch

from cointos_scheduler import chat, control_socket


class SnapshotPortability(unittest.TestCase):
    def test_idle_snapshot_rewinds_after_eviction_and_changed_tail(self):
        for kind in ('kv', 'recurrent'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                config = {'namespace': 'portable', 'cache_directory': directory,
                          'cache_identity': 'fixture', 'prefix_selection': True}
                saved = [1, 2, 3, 4, 7, 8]
                desired = [1, 2, 3, 4, 9]
                state = []
                calls = []
                def call(config, op, **body):
                    calls.append(op)
                    if op == 'save':
                        return {'tokens': len(saved), 'bytes': 10, 'handle': body['name'],
                                'rewind_prefixes': [1, 3]}
                    if op == 'restore':
                        state[:] = saved
                        return {'restored': True}
                    if op == 'select':
                        # KV and recurrent snapshots use their own native rewind;
                        # only the complete model state at a saved point is valid.
                        self.assertEqual(body['tokens'], desired)
                        state[:] = state[:3]
                        return {'tokens': state[:]}
                    raise AssertionError(op)
                with patch.object(control_socket, 'call', side_effect=call):
                    control_socket.checkpoint(config, 0, saved, 'idle', 'portable:source')
                    # The only complete file is idle state, with a divergent tail.
                    restored = control_socket.restore_prefix(config, 0, desired, 'portable:target', 2,
                                                              {'snapshot_restore_owner': True})
                    self.assertIsNone(control_socket.restore_prefix(config, 0, desired, 'portable:target', 3,
                                                                    {'snapshot_restore_owner': True}))
                    self.assertIsNone(control_socket.restore_prefix(config, 0, desired, 'portable:target', 0, {}))
                self.assertEqual(restored['tokens'], desired[:3])
                self.assertEqual(calls, ['save', 'restore', 'select'])

    def test_pressure_prefers_snapshot_owner_and_never_reclaims_executing_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {'namespace': 'portable', 'cache_directory': directory, 'cache_identity': 'fixture'}
            calls = []
            def call(config, op, **body):
                calls.append((op, body))
                if op == 'save':
                    return {'tokens': 3, 'bytes': 1, 'handle': body['name']}
                if op == 'residents':
                    return {'identity': 'fixture', 'owners': ['portable:running', 'portable:parent', 'other:foreign']}
                return {}
            with patch.object(control_socket, 'call', side_effect=call):
                control_socket.checkpoint(config, 0, [1, 2, 3], 'guard', 'portable:parent')
                reclaimed = control_socket.reclaim_inactive(config, {'portable:running'})
            self.assertEqual(reclaimed, {'owner': 'portable:parent', 'snapshot_backed': True})
            self.assertEqual(calls[-1], ('release_residents', {'owners': ['portable:parent']}))

    def test_resident_decode_does_not_scan_snapshot_manifests(self):
        config = {'namespace': 'portable', 'model': 'fixture', 'snapshots': True, 'prefix_selection': True}
        state = {'engine_identity': 'fixture', 'prompt': [65], 'generated': [],
                 'reader': chat.reader({}, '', lambda text: list(text.encode())),
                 'text': '', 'reasoning': '', 'started': 0}
        def call(config, op, **body):
            if op == 'info':
                return {'identity': 'fixture', 'snapshot_restore_owner': True, 'resident_switch': True}
            if op == 'select':
                return {'tokens': [65]}
            if op == 'think':
                return {'tokens': [66], 'held': 2, 'done': True}
            if op == 'text':
                return {'content': 'B'}
            raise AssertionError(op)
        with patch.object(control_socket, 'call', side_effect=call), \
             patch.object(control_socket, 'restore_prefix', side_effect=AssertionError('warm decode scanned manifests')):
            result = control_socket.step(config, 'target', {'max_tokens': 1}, state)
        self.assertTrue(result['done'])
        self.assertEqual(result['state']['generated'], [66])

    def test_restore_longer_snapshot_over_partial_resident_and_continue(self):
        for kind in ('kv', 'recurrent'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                config = {'namespace': 'portable', 'cache_directory': directory,
                          'cache_identity': 'fixture', 'prefix_selection': True}
                states = {'portable:source': [1, 2, 3, 4]}
                snapshots = {}
                selected = ['portable:source']
                effects = []

                def call(config, op, **body):
                    effects.append((op, body))
                    if op == 'save':
                        # The representation is exclusively the adapter's concern.
                        tokens = list(states[selected[0]])
                        payload = bytes(tokens) if kind == 'kv' else {'tokens': tokens, 'recurrent': sum(tokens), 'draft': 7}
                        snapshots[body['name']] = payload
                        return {'tokens': len(tokens), 'bytes': 123, 'handle': body['name']}
                    if op == 'restore':
                        payload = snapshots.get(body['name'])
                        if payload is None:
                            return {'restored': False}
                        if kind == 'recurrent':
                            self.assertEqual(payload['recurrent'], sum(payload['tokens']))
                            self.assertEqual(payload['draft'], 7)
                            tokens = payload['tokens']
                        else:
                            tokens = list(payload)
                        states[body['owner']] = list(tokens)
                        return {'restored': True, 'tokens': len(tokens), 'handle': body['name']}
                    if op == 'select':
                        selected[0] = body['owner']
                        tokens = states.setdefault(selected[0], [])
                        desired = body.get('tokens')
                        self.assertTrue(desired is None or desired[:len(tokens)] == tokens)
                        return {'tokens': list(tokens)}
                    if op == 'prefill':
                        self.assertEqual(states[selected[0]], body['tokens'][:body['held']])
                        states[selected[0]] = body['tokens']
                        return {'prefill_tokens': len(body['tokens']) - body['held']}
                    if op == 'release_residents':
                        for owner in body['owners']:
                            states.pop(owner, None)
                        return {}
                    raise AssertionError(op)

                with patch.object(control_socket, 'call', side_effect=call):
                    control_socket.checkpoint(config, 0, states['portable:source'], 'history')
                    del states['portable:source']
                    states['portable:target'] = [1]
                    desired = [1, 2, 3, 4, 5]
                    restored = control_socket.restore_prefix(
                        config, 0, desired, 'portable:target', 1,
                        {'snapshot_restore_owner': True})
                    self.assertEqual(restored['tokens'], desired[:4])
                    control_socket.call(config, 'prefill', lane=0, tokens=desired, held=4)
                    self.assertEqual(states['portable:target'], desired)
                    self.assertEqual([body['held'] for op, body in effects if op == 'prefill'], [4])
                    self.assertFalse(any(op == 'release_residents' for op, body in effects))

    def test_failed_restore_discards_stale_partial_cursor(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {'namespace': 'portable', 'cache_directory': directory, 'cache_identity': 'fixture'}
            def call(config, op, **body):
                if op == 'save':
                    return {'tokens': 3, 'bytes': 1, 'handle': body['name']}
                if op == 'restore':
                    raise RuntimeError('snapshot evicted')
                return {'tokens': []} if op == 'select' else {}
            with patch.object(control_socket, 'call', side_effect=call):
                control_socket.checkpoint(config, 0, [1, 2, 3], 'prefix')
                restored = control_socket.restore_prefix(config, 0, [1, 2, 3, 4], 'portable:target', 1)
                self.assertEqual(restored['tokens'], [])

    def test_stale_epoch_and_divergent_tokens_do_not_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {'namespace': 'portable', 'cache_directory': directory, 'cache_identity': 'fixture'}
            with patch.object(control_socket, 'call', return_value={'tokens': 3, 'bytes': 1, 'handle': 'opaque'}) as native:
                control_socket.checkpoint(config, 0, [1, 2, 3], 'prefix')
                native.reset_mock()
                self.assertIsNone(control_socket.restore_prefix(config, 0, [1, 7, 3], 'portable:target'))
                self.assertIsNone(control_socket.restore_prefix({**config, 'cache_identity': 'new-epoch'}, 0, [1, 2, 3], 'portable:target'))
                native.assert_not_called()
