import tempfile
import unittest
from cointos_scheduler import service,inference_control

class Controls(unittest.TestCase):
    def test_controls_survive_replacement_without_rebinding_backends(self):
        with tempfile.TemporaryDirectory() as root:
            config={'backends':{'local':{'mode':'step','location':'local','model':'generated','adapter':'cointos_scheduler.control_socket','socket':'/generated'}}}
            first=service.application(root,config,'http://generated')['service']
            signature=service.backend_signature(first['config']['backends']['local'])
            inference_control.apply(first,{'chunk_tokens':128,'slice_seconds':5,'read_chunk_tokens':1024})
            second=service.application(root,config,'http://generated')['service']
            self.assertEqual(inference_control.settings(second)['chunk_tokens'],128)
            self.assertEqual(service.backend_signature(second['config']['backends']['local']),signature)
            self.assertEqual(second['config']['backends']['local']['read_chunk_tokens'],1024)
            for change in ({'chunk_tokens':False},{'slice_seconds':float('nan')},{'read_chunk_tokens':0}):
                with self.assertRaises(ValueError):inference_control.apply(second,change)
            second['pools']={'local':{'test':{'owner':'generated','native':{'prompt':[1,2],'generated':[3],'text':'PRIVATE_CANARY'},'native_metrics':{},'body':{'messages':'PRIVATE_CANARY'}}}}
            self.assertNotIn('PRIVATE_CANARY',str(inference_control.snapshot(second)))
