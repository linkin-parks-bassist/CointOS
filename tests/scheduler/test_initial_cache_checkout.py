"""Cold context selection reuses an initial checkout after resident eviction."""
import tempfile
import unittest
from unittest.mock import patch

from cointos_scheduler import control_socket


class InitialCacheCheckout(unittest.TestCase):
    def test_changed_startup_reuses_native_initial_segment_without_reviving_old_context(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {'namespace': 'portable', 'model': 'fixture', 'cache_directory': directory,
                      'snapshots': True, 'prefix_selection': True, 'initial_prefill_chunk_tokens': 512}
            owners, snapshots, selected, prefills = {}, {}, [None], []

            def call(config, op, **body):
                if op == 'info':
                    return {'identity': 'fixture', 'resident_switch': True, 'prompt_guard': True,
                            'snapshot_restore_owner': True, 'snapshot_checkouts': True, 'owners': list(owners)}
                if op == 'render':
                    prompt = ''.join('<' + m['role'] + '>' + m.get('content', '') for m in body['messages']) + '<assistant>'
                    return {'prompt': prompt, 'tokens': list(prompt.encode())}
                if op == 'tokenize':
                    return {'tokens': list(body['text'].encode())}
                if op == 'select':
                    selected[0] = body['owner']
                    tokens = owners.setdefault(selected[0], [])
                    desired = body.get('tokens')
                    return {'tokens': list(tokens) if desired is None or desired[:len(tokens)] == tokens else []}
                if op == 'prefill':
                    held = body['held']
                    self.assertEqual(owners[selected[0]], body['tokens'][:held])
                    prefills.append((held, len(body['tokens']) - held))
                    owners[selected[0]] = list(body['tokens'])
                    return {'prefill_tokens': len(body['tokens']) - held}
                if op == 'think':
                    owners[selected[0]] += [111, 107]
                    return {'tokens': [111, 107], 'held': len(owners[selected[0]]), 'done': True}
                if op == 'text':
                    return {'content': bytes(body['tokens']).decode()}
                if op == 'save':
                    snapshots[body['name']] = list(owners[selected[0]])
                    return {'tokens': len(owners[selected[0]]), 'bytes': 100, 'handle': body['name']}
                if op == 'restore':
                    if body['name'] not in snapshots:
                        return {'restored': False}
                    owners[body['owner']] = list(snapshots[body['name']])
                    return {'restored': True, 'tokens': len(owners[body['owner']]), 'handle': body['name']}
                if op == 'release_residents':
                    for owner in body['owners']:
                        owners.pop(owner, None)
                    return {}
                raise AssertionError(op)

            initial = 'Stable native instructions and tools. ' * 20
            old = {'messages': [{'role': 'system', 'content': initial},
                                {'role': 'system', 'content': 'OLD AGENT STARTUP'},
                                {'role': 'user', 'content': 'OLD SELECTED EVENT WINDOW'}], 'stream': True}
            with patch.object(control_socket, 'call', side_effect=call):
                state = None
                for _ in range(10):
                    result = control_socket.step(config, 'agent', old, state)
                    state = result['state']
                    if result['done']:
                        break
                self.assertTrue(result['done'])
                expected = state['initial'][0]
                self.assertGreater(expected, 500)
                control_socket.capture_residents(config, 'agent')
                owners.clear()
                prefills.clear()
                # Logical cold selection after expiry changes startup and history.
                fresh = {'messages': [{'role': 'system', 'content': initial},
                                      {'role': 'system', 'content': 'CURRENT AGENT STARTUP'},
                                      {'role': 'user', 'content': 'CURRENT SELECTED EVENT WINDOW'}], 'stream': True}
                state = None
                for _ in range(10):
                    result = control_socket.step(config, 'agent', fresh, state)
                    state = result['state']
                    if result['done']:
                        break
            self.assertTrue(result['done'])
            self.assertEqual(prefills[0][0], expected)
            self.assertEqual(sum(count for held, count in prefills), len(state['prompt']) - expected)
            prompt = bytes(state['prompt']).decode()
            self.assertIn('CURRENT SELECTED EVENT WINDOW', prompt)
            self.assertNotIn('OLD SELECTED EVENT WINDOW', prompt)
            self.assertNotIn('OLD AGENT STARTUP', prompt)
