import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch
from agent_events import handoff


class Ownership(unittest.TestCase):
    def test_activation_follows_exclusive_source_stop_and_preserves_rollback_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);operations=[]
            config={'identity':'identity','source_unit':'old.service','target_units':['runtime@profile','events@profile'],
                'marker':str(root/'owner.json'),'dropin':str(root/'old.service.d/bridge.conf'),
                'exporter':{'module':'fixture','arguments':{}}}
            receipt={'id':'identity','state':'staged','history_events':16}
            def api(component,action,body=None):
                operations.append((component,action))
                if action=='imports':return [receipt] if body is None else receipt
                if action in ('instances','events'):return []
                if action=='imports/identity/activate':
                    self.assertTrue(any(v==('systemctl','stop','old.service') for v in operations))
                    self.assertTrue((root/'owner.json').exists())
                    return {**receipt,'state':'active'}
                return {'ready':True}
            def systemctl(*args):operations.append(('systemctl',*args));return ''
            with (patch.object(handoff,'systemctl',side_effect=systemctl),patch.object(handoff.subprocess,'run',return_value=types.SimpleNamespace(stdout='enabled')),
                patch.object(handoff.importlib,'import_module',return_value=types.SimpleNamespace(export=lambda:{}))):
                result=handoff.transfer(config,api)
            self.assertEqual(result['state'],'active')
            self.assertTrue(json.loads((root/'owner.json').read_text())['source_enabled'])
            self.assertIn('ConditionPathExists=!',(root/'old.service.d/bridge.conf').read_text())

    def test_failed_source_capture_restores_original_consumer(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);commands=[]
            config={'identity':'identity','source_unit':'old.service','target_units':['runtime','events'],
                'marker':str(root/'owner'),'dropin':str(root/'dropin'),'exporter':{'module':'fixture','arguments':{}}}
            def api(component,action,body=None):
                return [] if action=='instances' else [{'id':'identity','state':'staged'}]
            def capture():raise ValueError('pending input cannot be discarded')
            with (patch.object(handoff,'systemctl',side_effect=lambda *a:commands.append(a)),patch.object(handoff.subprocess,'run',return_value=types.SimpleNamespace(stdout='enabled')),
                patch.object(handoff.importlib,'import_module',return_value=types.SimpleNamespace(export=capture))):
                with self.assertRaisesRegex(ValueError,'pending input'):
                    handoff.transfer(config,api)
            self.assertEqual(commands,[('stop','old.service'),('start','old.service')])
