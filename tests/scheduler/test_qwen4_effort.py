import json
import unittest
from unittest.mock import patch

from cointos_scheduler import control_socket, reasoning


class Qwen4Effort(unittest.TestCase):
    def test_presets_and_overrides(self):
        for level, cap in [('low', 1024), ('high', 3072), ('xhigh', 4096), ('off', None)]:
            template, budget, sampling = reasoning.qwen4_options({'reasoning_effort': level.upper()}, {})
            self.assertEqual(template['reasoning_effort'], level)
            self.assertEqual(budget, cap)
            self.assertEqual(sampling, dict(temperature=1.0 if cap else 0.7,
                top_p=0.95 if cap else 0.8, top_k=20, min_p=0.0,
                repeat_penalty=1.0, presence_penalty=0.0 if cap else 1.5))
        self.assertEqual(reasoning.qwen4_options({}, {})[1], 1024)
        self.assertEqual(reasoning.qwen4_options({'reasoning': {'max_tokens': 42}}, {})[1], 42)
        self.assertIsNone(reasoning.qwen4_options({'enable_thinking': False}, {})[1])

    def test_close_enters_retained_prefix_before_streaming_answer(self):
        for natural, looping in ((False, False), (True, False), (False, True)):
            chunk = 128 if looping else 4
            held, frames, batches = [], [], []
            pieces = {1: 'why', 2: '</think>', 3: 'answer'}
            def call(config, op, **kw):
                if op == 'info':
                    return dict(identity='native', resident_switch=True)
                if op == 'render':
                    self.assertEqual(kw['chat_template_kwargs']['reasoning_effort'], 'low')
                    return dict(prompt='<|im_start|>assistant\n<think>', tokens=[99])
                if op == 'tokenize':
                    self.assertTrue(kw['allow_special'])
                    return dict(tokens=[2])
                if op == 'select':
                    return dict(tokens=held[:])
                if op == 'prefill':
                    self.assertEqual(kw['held'], len(held))
                    held[:] = kw['tokens']
                    return {}
                if op == 'think':
                    self.assertEqual(kw['tokens'], held)
                    self.assertEqual(kw['sampling']['top_k'], 20)
                    self.assertEqual(kw['sampling']['temperature'], 0.4)
                    batches.append(kw['max_new'])
                    new = [3] if 2 in held else [1, 2] if natural else [1] * kw['max_new']
                    held.extend(new)
                    for token in new:
                        kw['on_frame']([token], pieces[token].encode())
                    return dict(tokens=new, held=len(held), done=new == [3])
                if op == 'text':
                    return dict(content=''.join(pieces[t] for t in kw['tokens']))
                raise AssertionError(op)

            config = dict(namespace='test', model='Qwen4-35B-A3B-Q4_K_M', chunk_tokens=chunk)
            body = dict(messages=[dict(role='user', content='test')], stream=True,
                        reasoning_max_tokens=256 if looping else 5, temperature=0.4)
            state = None
            with patch.object(control_socket, 'call', side_effect=call):
                for _ in range(8):
                    result = control_socket.step(config, 'job', body, state, on_chunk=frames.append)
                    state = json.loads(json.dumps(result['state']))
                    if result['done']:
                        break
            self.assertTrue(result['done'])
            self.assertEqual(batches, [chunk, chunk] if natural or looping else [4, 1, 4])
            expected = 128 if looping else 1 if natural else 5
            self.assertEqual(held, [99] + [1] * expected + [2, 3])
            self.assertEqual(state['text'], 'answer')
            self.assertEqual(state['reasoning'], 'why' * expected)
            self.assertIn('"content": "answer"', frames[-1])
