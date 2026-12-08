"""The managed runner configuration is independent of station project settings."""
import pytest
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from cointos_scheduler import worker


@pytest.mark.slow  # drives a real native OpenCode worker
class NativeConfiguration(unittest.TestCase):
    def test_station_config_cannot_disable_runtime_provider(self):
        with tempfile.TemporaryDirectory(prefix='runtime-native-config-') as temp:
            root=Path(temp);station=root/'station';station.mkdir();directory=root/'native';directory.mkdir()
            (station/'opencode.json').write_text(json.dumps({'policies':[{'action':'provider.use','resource':'*','effect':'deny'}]}))
            config={'backends':{'fixture':{'mode':'request','location':'local','model':'fixture'}}}
            instance={'id':'fixture','backend':'fixture','station':{'directory':str(station),'tools':[]}}
            original_environment=worker.environment
            def project_enabled(*args):
                env=original_environment(*args);env['OPENCODE_CONFIG_PROJECT_DISABLE']='0';return env
            with patch.object(worker,'environment',side_effect=project_enabled):
                prior,url,_=worker.launch(directory,instance,config,'http://127.0.0.1:1','generated-token')
            try:
                password=(directory/'password').read_text()
                providers=worker.native(url,password,'provider')['data']
                self.assertFalse(any(p['id']=='runtime' for p in providers))
            finally:
                prior.terminate();prior.wait(timeout=10)
            process,url,env=worker.launch(directory,instance,config,'http://127.0.0.1:1','generated-token')
            try:
                self.assertEqual(env['OPENCODE_CONFIG_PROJECT_DISABLE'],'1')
                password=(directory/'password').read_text()
                deadline=time.monotonic()+10
                while True:
                    providers=worker.native(url,password,'provider')['data']
                    if any(p['id']=='runtime' for p in providers):break
                    if time.monotonic()>=deadline:self.fail('managed runtime provider never became available')
                    time.sleep(.05)
                models=worker.native(url,password,'model')['data']
                self.assertTrue(any(m.get('providerID')=='runtime' and m.get('id')=='default' for m in models))
            finally:
                process.terminate();process.wait(timeout=10)


class NativeWebSearchConfiguration(unittest.TestCase):
    def test_websearch_provider_configured_when_tool_granted(self):
        runtime_cfg = {'backends': {'local': {'mode': 'request', 'location': 'local', 'model': 'fixture'}}}
        opencode_cfg = {'backends': {'hosted': {'mode': 'opencode', 'provider': 'github-copilot', 'model': 'fixture'}}}
        for cfg, backend in ((runtime_cfg, 'local'), (opencode_cfg, 'hosted')):
            granted = worker.settings(
                {'id': 'a', 'backend': backend, 'station': {'directory': '/tmp', 'tools': ['*']}},
                'http://127.0.0.1:1', 'tok', cfg,
            )
            self.assertEqual(granted['websearch'], {'provider': 'random'})
            explicit = worker.settings(
                {'id': 'b', 'backend': backend, 'station': {'directory': '/tmp', 'tools': ['websearch']}},
                'http://127.0.0.1:1', 'tok', cfg,
            )
            self.assertEqual(explicit['websearch'], {'provider': 'random'})
            restricted = worker.settings(
                {'id': 'c', 'backend': backend, 'station': {'directory': '/tmp', 'tools': ['read', 'webfetch']}},
                'http://127.0.0.1:1', 'tok', cfg,
            )
            self.assertIs(restricted['websearch'], False)
