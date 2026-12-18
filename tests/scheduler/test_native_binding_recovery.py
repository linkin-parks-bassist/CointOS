"""A foreign control client must not turn a live native turn into a failure.

The engine binds one owner at a time and its admission lock covers one control
call, not the scheduler's select plus prefill/think pair. A direct ``/v1`` chat
request or another control client can stash this execution's image between those
calls; the failed operation commits nothing, so the scheduler reselects its owner
and retries instead of reporting an inference failure. If the retained tokens
were discarded too, the same path becomes bounded cache-loss recovery.
"""
import tempfile
import unittest
from unittest.mock import patch

from cointos_scheduler import control_socket


class _Engine:
    def __init__(self, evict_on_steal=False):
        self.owners = {}
        self.active = {}
        self.rejected = {'prefill': 0, 'think': 0}
        self.steal = {'prefill': 1, 'think': 1}
        self.evict_on_steal = evict_on_steal

    def __call__(self, config, op, *, on_frame=None, **body):
        if op in ('info', 'residents'):
            return {'epoch': 'generated', 'experimental_cache_switch': True,
                    'identity': 'generated', 'resident_switch': True,
                    'prompt_guard': True, 'owners': list(self.owners),
                    'resident_state_bytes': 1}
        if op == 'tokenize':
            return {'tokens': list(body['content'].encode())}
        if op == 'text':
            return {'content': bytes(body['tokens']).decode()}
        if op == 'render':
            text = ''.join(
                '<|im_start|>' + m['role'] + '\n' + m.get('content', '') + '<|im_end|>\n'
                for m in body['messages']
            ) + '<|im_start|>assistant\nWXYZ'
            return {'prompt': text, 'tokens': list(text.encode())}
        if op == 'select':
            lane = body.get('lane', 0)
            owner = body['owner']
            self.active[lane] = owner
            row = self.owners.setdefault(owner, {'tokens': []})
            wanted = body.get('tokens')
            if wanted is None:
                tokens = row['tokens']
            else:
                tokens = max(
                    (value for value in (row['tokens'],) if wanted[:len(value)] == value),
                    key=len, default=[],
                )
            return {'tokens': tokens}
        if op == 'release_residents':
            for owner in body['owners']:
                self.owners.pop(owner, None)
                for lane, current in list(self.active.items()):
                    if current == owner:
                        self.active.pop(lane, None)
            return {}
        if op in ('prefill', 'think'):
            lane = body.get('lane', 0)
            owner = self.active.get(lane)
            if self.steal.get(op):
                self.steal[op] = 0
                self.rejected[op] += 1
                if self.evict_on_steal:
                    self.owners.pop(owner, None)
                self.active.pop(lane, None)
                raise RuntimeError('native control: qwen4_serve: ' + op + ' requires the bound owner')
            if owner not in self.owners:
                raise RuntimeError('native control: qwen4_serve: ' + op + ' requires the bound owner')
            row = self.owners[owner]
            tokens = body['tokens']
            if op == 'prefill':
                row['tokens'] = tokens
                return {'position': len(tokens), 'prefill_tokens': len(tokens) - body['held'],
                        'cache_tokens': body['held'], 'prefill_seconds': 0.01}
            new = [111, 107]
            row['tokens'] = tokens + new
            return {'tokens': new, 'held': len(row['tokens']), 'done': True,
                    'generation_seconds': 0.02, 'prefill_seconds': 0.01}
        raise AssertionError(op)


class NativeBindingRecovery(unittest.TestCase):
    def _run(self, engine=None, expect_cache_reset=False):
        engine = engine or _Engine()
        with patch.object(control_socket, 'call', engine), tempfile.TemporaryDirectory() as temp:
            cfg = {'url': 'http://generated', 'model': 'generated',
                   'namespace': 'test', 'prefix_selection': True, 'read_chunk_tokens': 64,
                   'chunk_tokens': 128, 'cache_directory': temp}
            body = {'messages': [{'role': 'user', 'content': 'Generated task'}], 'stream': True}
            state = None
            resets = 0
            for _ in range(20):
                result = control_socket.step(cfg, 'one', body, state)
                state = result['state']
                resets += bool(result.get('cache_reset'))
                if result['done']:
                    break
            self.assertTrue(result['done'])
            self.assertIn('"content": "ok"', ''.join(result['chunks']))
            self.assertEqual(resets, 1 if expect_cache_reset else 0)
            self.assertEqual(engine.active.get(0), 'test:one')
            return engine

    def test_foreign_rebind_between_select_and_operation_is_retried(self):
        engine = self._run()
        self.assertEqual(engine.rejected, {'prefill': 1, 'think': 1})

    def test_foreign_rebind_that_discards_retained_tokens_recovers_through_cache_loss(self):
        engine = _Engine(evict_on_steal=True)
        engine.steal = {'prefill': 0, 'think': 1}
        self._run(engine, expect_cache_reset=True)
        self.assertEqual(engine.rejected, {'prefill': 0, 'think': 1})


if __name__ == '__main__':
    unittest.main()
