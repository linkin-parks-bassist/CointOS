"""Nonstream native replies retain the same reasoning/content as stream replies."""
import json
import unittest
from unittest.mock import patch
from cointos_scheduler import control_socket

class NativeCompletion(unittest.TestCase):
    def test_reasoning_is_not_lost_when_a_caller_requests_nonstream_output(self):
        def call(config,op,**body):
            if op=='info':return {'resident_switch':True,'identity':'fixture'}
            if op=='select':return {'tokens':[1]}
            if op=='think':return {'tokens':[2],'held':2,'done':True}
            if op=='text':return {'content':'Generated thought</think>\n\nGenerated answer'}
            raise AssertionError(op)
        state={'engine_identity':'fixture','prompt':[1],'generated':[],'text':'','reasoning':'',
               'reader':{'thinking':True,'tools':[]},'started':1}
        with patch.object(control_socket,'call',side_effect=call):
            result=control_socket.step({'namespace':'fixture','model':'generated'},'client',{'stream':False,'max_tokens':8},state)
        self.assertTrue(result['done'])
        message=json.loads(result['chunks'][0])['choices'][0]['message']
        self.assertEqual(message['reasoning_content'],'Generated thought')
        self.assertEqual(message['content'],'Generated answer')

    def test_early_stop_inside_thinking_prefills_close_before_answer(self):
        for stream in (True, False):
            held = [1]
            pieces = {2: 'Partial', 3: '</think>', 4: 'Answer'}
            def call(config, op, **body):
                if op == 'info': return {'resident_switch': True, 'identity': 'fixture'}
                if op == 'select': return {'tokens': held[:]}
                if op == 'think':
                    new = [2] if held == [1] else [4]
                    held.extend(new)
                    return {'tokens': new, 'held': len(held), 'done': True}
                if op == 'text': return {'content': ''.join(pieces[i] for i in body['tokens'])}
                if op == 'tokenize':
                    self.assertEqual(body['text'], '</think>')
                    self.assertTrue(body['allow_special'])
                    return {'tokens': [3]}
                if op == 'prefill':
                    self.assertEqual(body['tokens'], [1, 2, 3])
                    held[:] = body['tokens']
                    return {'held': len(held)}
                raise AssertionError(op)

            state = {'engine_identity': 'fixture', 'prompt': [1], 'generated': [], 'text': '',
                     'reasoning': '', 'reader': {'thinking': True, 'tools': []}, 'started': 1}
            with patch.object(control_socket, 'call', side_effect=call):
                def step():
                    return control_socket.step({'namespace': 'fixture', 'model': 'generated'},
                                               'client', {'stream': stream, 'max_tokens': 8}, state)
                first = step()
                self.assertFalse(first['done'])
                self.assertNotIn('[DONE]', ''.join(first['chunks']))
                self.assertFalse(step()['done'])
                final = step()
                self.assertTrue(final['done'])
                self.assertIn('Answer', ''.join(final['chunks']))
                self.assertEqual(state['reasoning'], 'Partial')
                self.assertEqual(held, [1, 2, 3, 4])

    def test_close_replaces_retained_end_token_and_respects_output_limit(self):
        state = {'reader': {}, 'generated': [2, 5]}
        def call(config, op, **body):
            if op == 'tokenize': return {'tokens': [3]}
            return {'content': {3: '</think>', 5: '<|im_end|>'}[body['tokens'][0]]}
        with patch.object(control_socket, 'call', side_effect=call):
            self.assertFalse(control_socket._close_early_thought({}, state, 'Partial', 3))
            self.assertEqual(state['generated'], [2, 5])
            self.assertTrue(control_socket._close_early_thought({}, state, 'Partial<|im_end|>', 3))
            self.assertEqual(state['generated'], [2, 3])

    def test_second_empty_stop_does_not_loop_or_report_success(self):
        state = {'engine_identity': 'fixture', 'prompt': [1], 'generated': [2, 3], 'text': '',
                 'reasoning': 'Partial', 'reader': {'thinking': True}, 'started': 1,
                 'recovered_thought': True}
        def call(config, op, **body):
            if op == 'info': return {'resident_switch': True, 'identity': 'fixture'}
            if op == 'select': return {'tokens': [1, 2, 3]}
            if op == 'think': return {'tokens': [], 'held': 3, 'done': True}
            if op == 'text': return {'content': 'Partial</think>'}
            raise AssertionError(op)
        with patch.object(control_socket, 'call', side_effect=call):
            with self.assertRaisesRegex(RuntimeError, 'without an answer'):
                control_socket.step({'namespace': 'fixture', 'model': 'generated'}, 'client', {}, state)
