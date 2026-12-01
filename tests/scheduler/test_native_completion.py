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
