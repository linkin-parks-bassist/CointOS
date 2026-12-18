import tempfile
import unittest
from unittest import mock
from cointos_scheduler import control_socket as control, service, inference_control

class Controls(unittest.TestCase):
    def test_snapshot_headroom_does_not_double_count_locked_weights(self):
        gib = 1024 ** 3
        backend = {'mode': 'step', 'location': 'local', 'model': 'fixture',
                   'adapter': 'cointos_scheduler.control_socket', 'url': 'http://engine',
                   'weights_bytes': 66 * gib, 'reserve_bytes': 12 * gib}
        svc = {'config': {'backends': {'local': backend}, 'slice_seconds': 5}, 'pools': {}}
        with mock.patch.object(control, 'call', return_value={'identity': 'fixture'}), \
             mock.patch.object(control, 'available_bytes', return_value=20 * gib), \
             mock.patch.object(control, 'locked_bytes', return_value=66 * gib), \
             mock.patch.dict(control._WEIGHTS_RESIDENT, {}, clear=True):
            snap = inference_control.snapshot(svc)
        self.assertEqual(snap['memory']['headroom_bytes'], 20 * gib - 12 * gib)
        self.assertFalse(snap['memory']['models'][0]['weights_reclaimable'])

    def test_snapshot_reports_last_request_mode_usage(self):
        svc={'config':{'backends':{},'slice_seconds':5},'pools':{},
             'instance_usage':{'generated':{'prompt_tokens':90000,'completion_tokens':100,
                                            'total_tokens':90100,'at':123}}}
        snap=inference_control.snapshot(svc)
        entry=snap['instances']['generated']
        self.assertEqual(entry['last_prompt_tokens'],90000)
        self.assertEqual(entry['last_total_tokens'],90100)
        self.assertEqual(entry['last_usage_at'],123)
        self.assertFalse(entry['active'])

    def test_reprefill_reports_reading_without_resetting_decoder_or_hiding_stall(self):
        svc={'config':{'backends':{},'slice_seconds':5},'pools':{'local':{}}}
        job={'owner':'generated','native':{'prompt':[1,2],'generated':[3,4]}}
        svc['pools']['local']['test']=job
        with mock.patch.object(inference_control.time,'time',return_value=100):
            inference_control.progress(svc,job,{'native_metrics':{'tokens':[3,4],'generation_seconds':1}})
        self.assertFalse(inference_control.snapshot(svc)['requests'][0]['reading'])
        with mock.patch.object(inference_control.time,'time',return_value=200):
            inference_control.progress(svc,job,{'native_metrics':{'prefill_tokens':1,'cache_tokens':0}})
        snap=inference_control.snapshot(svc)
        self.assertTrue(snap['requests'][0]['reading'])
        self.assertEqual(snap['requests'][0]['last_step_phase'],'prefill')
        self.assertEqual(snap['instances']['generated']['generated_tokens'],2)
        self.assertEqual(snap['instances']['generated']['updated_at'],200)
        # Sampling is not progress and must not refresh the stall clock.
        with mock.patch.object(inference_control.time,'time',return_value=900):
            self.assertEqual(inference_control.snapshot(svc)['instances']['generated']['updated_at'],200)
        with mock.patch.object(inference_control.time,'time',return_value=901):
            inference_control.progress(svc,job,{'native_metrics':{'tokens':[5],'generation_seconds':1}})
        snap=inference_control.snapshot(svc)
        self.assertFalse(snap['requests'][0]['reading'])
        self.assertEqual(snap['requests'][0]['last_step_phase'],'decode')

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
