import json
from pathlib import Path
import socketserver
import tempfile
import threading
import unittest
from unittest.mock import patch
from cointos_scheduler import control_socket as control


class NativeControl(unittest.TestCase):
    def test_reserved_weight_bytes_accounts_for_host_locked_weights(self):
        gib = 1024 ** 3
        config = {'weights_bytes': 66 * gib}
        with patch.object(control, 'locked_bytes', return_value=65 * gib):
            self.assertEqual(control.reserved_weight_bytes(config, {}), gib)
            self.assertEqual(control.reserved_weight_bytes(config, {'weights_resident': True}), 0)
        with patch.object(control, 'locked_bytes', return_value=0):
            self.assertEqual(control.reserved_weight_bytes(config, {}), 66 * gib)

    def test_locked_weights_do_not_block_cold_resident_admission(self):
        gib = 1024 ** 3
        config = {'namespace': 'fixture', 'model': 'fixture', 'weights_bytes': 66 * gib,
                  'reserve_bytes': 12 * gib, 'chunk_tokens': 16}
        info = {'resident_switch': True, 'identity': 'fixture',
                'resident_state_bytes': 58 * 1024 ** 2}
        body = {'messages': [{'role': 'user', 'content': 'fixture'}], 'stream': False}

        def call(_config, op, **_kwargs):
            if op == 'info':
                return info
            if op == 'residents':
                return {'owners': []}
            raise RuntimeError('entered native work')

        with patch.object(control, 'available_bytes', return_value=20 * gib), \
             patch.object(control, 'locked_bytes', return_value=65 * gib), \
             patch.object(control, 'call', side_effect=call):
            with self.assertRaisesRegex(RuntimeError, 'entered native work'):
                control.step(config, 'cold', body, None)

        called = []
        def reclaimable_call(_config, op, **_kwargs):
            called.append(op)
            if op == 'info':
                return info
            if op == 'residents':
                return {'owners': []}
            raise AssertionError(op)

        with patch.object(control, 'available_bytes', return_value=20 * gib), \
             patch.object(control, 'locked_bytes', return_value=0), \
             patch.object(control, 'call', side_effect=reclaimable_call):
            result = control.step(config, 'cold', body, None)
        self.assertEqual(result['blocked'], 'waiting for physical resident memory')
        self.assertEqual(called, ['info', 'residents'])

    def test_actual_control_wire_steps_residents_shared_prefix_and_snapshot_spill(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            residents, active, snapshots = {}, [None], {}
            calls = []
            class Handler(socketserver.StreamRequestHandler):
                def handle(self):
                    request = json.loads(self.rfile.readline())
                    calls.append(request)
                    op = request['op']
                    if op == 'info':
                        result = {'resident_switch': True, 'identity': 'fixture', 'resident_state_bytes': 1}
                    elif op == 'residents':
                        result = {'owners': list(residents)}
                    elif op == 'select':
                        active[0] = request['owner']
                        result = {'tokens': residents.setdefault(active[0], [])[:]}
                    elif op == 'release_residents':
                        for owner in request['owners']:
                            residents.pop(owner, None)
                        result = {}
                    elif op == 'render':
                        if request['messages'][0]['content'] == 'cache fixture':
                            text = ''.join('<|im_start|>' + item['role'] + '\n' + item['content'] + '<|im_end|>\n'
                                for item in request['messages']) + '<|im_start|>assistant\n'
                            result = {'tokens': [ord(char) + 1000 for char in text], 'prompt': text}
                        else:
                            prompt = [1,2] if request['messages'][-1]['content'] == '' else [1,2,3]
                            result = {'tokens': prompt, 'prompt': '<|im_start|>assistant\n'}
                    elif op == 'prefill':
                        residents[active[0]] = request['tokens'][:]
                        result = {'held': len(request['tokens'])}
                    elif op == 'think':
                        new = [11] if 10 in residents[active[0]] else [10]
                        residents[active[0]].extend(new)
                        result = {'tokens': new, 'held': len(residents[active[0]]), 'done': new == [11]}
                    elif op == 'text':
                        result = {'content': ''.join({10:'Hi',11:'!'}[t] for t in request['tokens'])}
                    elif op == 'save':
                        self.assert_name(request['name'])
                        snapshots[request['name']] = residents[active[0]][:]
                        (root / 'native').mkdir(exist_ok=True)
                        (root / 'native' / (request['name'] + '.bin')).write_bytes(b'fixture-snapshot')
                        result = {'tokens': len(residents[active[0]]), 'bytes': 16}
                    elif op == 'restore':
                        residents[active[0]] = snapshots[request['name']][:]
                        result = {'tokens': len(residents[active[0]])}
                    else:
                        raise AssertionError(op)
                    self.wfile.write(json.dumps({'result': result}).encode() + b'\n')
                def assert_name(self, value):
                    if '/' in value:
                        raise AssertionError('native snapshot names are opaque basenames')
            server = socketserver.UnixStreamServer(str(root / 'control.sock'), Handler)
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
            thread.start()
            config = {'socket': str(root / 'control.sock'), 'namespace': 'isolated-runtime', 'model': 'fixture',
                'identity': 'fixture', 'snapshots': True, 'cache_directory': str(root / 'manifest'),
                'snapshot_directory': str(root / 'native'), 'spill_directory': str(root / 'disk'),
                'read_chunk_tokens': 2, 'chunk_tokens': 1}
            body = {'messages': [{'role':'system','content':'common'},{'role':'user','content':'fixture'}], 'stream': True}
            try:
                state, chunks = None, []
                for _ in range(8):
                    result = control.step(config, 'one', body, state)
                    state = result['state']
                    chunks.extend(result['chunks'])
                    if result['done']:
                        break
                self.assertTrue(result['done'])
                self.assertEqual(state['generated'], [10,11])
                self.assertIn('[DONE]', ''.join(chunks))
                names = [request['name'] for request in calls if request['op']=='save']
                self.assertEqual(len(names), 2)
                first = names[0]
                control.spill(config, first)
                self.assertFalse((root/'native'/(first+'.bin')).exists())
                self.assertTrue((root/'disk'/(first+'.bin')).exists())
                control.unspill(config, first)
                self.assertTrue((root/'native'/(first+'.bin')).exists())
                with self.assertRaises(ValueError):
                    control.spill(config, '../not-owned')
                control.release(config, 'one')
                fresh = control.step(config, 'two', body, None)
                self.assertFalse(fresh['done'])
                self.assertTrue(any(request['op']=='restore' for request in calls))
                self.assertFalse(any(request.get('owner','').startswith('coin') for request in calls))
                cache_config = {**config, 'namespace': 'history-fixture', 'cache_directory': str(root/'history-manifests'), 'read_chunk_tokens': 64}
                def finish(owner, body, settings=cache_config):
                    position = len(calls)
                    state = None
                    for _ in range(100):
                        result = control.step(settings, owner, body, state)
                        state = result['state']
                        if result['done']:
                            break
                    self.assertTrue(result['done'])
                    reads = sum(len(item['tokens']) - item['held'] for item in calls[position:] if item['op']=='prefill')
                    return state, reads, calls[position:]
                system = {'role':'system','content':'cache fixture'}
                one = {'role':'user','content':'event-one has stable full-event references'}
                two = {'role':'user','content':'event-two has stable full-event references'}
                first_body = {'messages':[system,one,{'role':'user','content':'Wake one'}], 'runtime_prefix_messages':2, 'stream':True}
                first_state, _, _ = finish('first-window', first_body)
                self.assertGreater(first_state['retained'], first_state['shared'])
                control.release(cache_config, 'first-window')
                second_body = {'messages':[system,one,two,{'role':'user','content':'Wake two'}], 'runtime_prefix_messages':3, 'stream':True}
                _, warm_reads, warm_calls = finish('extended-window', second_body)
                restored = [item['name'] for item in warm_calls if item['op']=='restore']
                kinds = {json.loads(path.read_text())['name']:json.loads(path.read_text())['kind']
                    for path in (root/'history-manifests').glob('*.json')}
                self.assertTrue(any(kinds[name]=='history' for name in restored))
                cold_config = {**cache_config, 'namespace':'cold-fixture', 'cache_directory':str(root/'cold-manifests')}
                _, cold_reads, _ = finish('cold-window', second_body, cold_config)
                self.assertLess(warm_reads, cold_reads)
                control.release(cache_config, 'extended-window')
                rollover = {'messages':[system,two,{'role':'user','content':'Wake two'}], 'runtime_prefix_messages':2, 'stream':True}
                _, _, rollover_calls = finish('rolled-window', rollover)
                restored = [item['name'] for item in rollover_calls if item['op']=='restore']
                self.assertTrue(restored)
                self.assertTrue(all(kinds[name]=='shared' for name in restored))
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
