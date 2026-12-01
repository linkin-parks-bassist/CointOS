"""Generated provider migration and real standard OpenCode private-client roundtrip."""
import pytest
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from cointos_scheduler import local_client,private_session


class LocalClient(unittest.TestCase):
    def test_provider_migration_preserves_other_providers_preferences_and_is_repeatable(self):
        bindings=[]
        def call(url,key,action,body=None):
            self.assertEqual(key,'GENERATED-ROOT')
            if action=='backends':return {'local':{'location':'local','context':131072,'output':8192}}
            if action=='instances' and body is None:return bindings
            self.assertEqual(action,'instances');bindings.append({**body,'state':'idle'});return bindings[-1]
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'token').write_text('GENERATED-ROOT');path=root/'opencode.json'
            path.write_text(json.dumps({'providers':{'cloud-fixture':{'settings':{'apiKey':'GENERATED-CLOUD'}}},'plugins':['fixture-plugin'],'permissions':{'edit':'allow'},'model':'cloud-fixture/model'}))
            with patch.object(local_client.client,'call',side_effect=call):
                local_client.configure('http://127.0.0.1:4212',root,path,provider='cointos')
                local_client.configure('http://127.0.0.1:4212',root,path,provider='cointos')
            settings=json.loads(path.read_text())
            self.assertEqual(len(bindings),1)
            self.assertEqual(settings['model'],'cloud-fixture/model')
            self.assertEqual(settings['providers']['cloud-fixture']['settings']['apiKey'],'GENERATED-CLOUD')
            self.assertEqual(settings['permissions'],{'edit':'allow'})
            self.assertEqual(len(settings['plugins']),2)
            self.assertNotEqual(settings['providers']['cointos']['settings']['apiKey'],'GENERATED-ROOT')
            self.assertEqual(path.stat().st_mode&0o777,0o600)

    @pytest.mark.slow
    @unittest.skipUnless(private_session.BINARY.is_file(),'standard OpenCode unavailable')
    def test_real_private_native_client_loads_provider_plugins_and_uses_generated_upstream(self):
        headers=[];bodies=[]
        class Provider(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                headers.append(dict(self.headers));bodies.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                delta={'id':'generated','object':'chat.completion.chunk','created':1,'model':'default',
                       'choices':[{'index':0,'delta':{'role':'assistant','content':'GENERATED-PRIVATE-OK'},'finish_reason':None}]}
                end={**delta,'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}
                raw=('data: '+json.dumps(delta)+'\n\ndata: '+json.dumps(end)+'\n\ndata: [DONE]\n\n').encode()
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        server=ThreadingHTTPServer(('127.0.0.1',0),Provider);threading.Thread(target=server.serve_forever,kwargs={'poll_interval': 0.01},daemon=True).start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory(prefix='cointos-private-',dir='/dev/shm') as temp:
            root=Path(temp);plugin=root/'client-plugin';plugin.mkdir();(plugin/'index.mjs').write_text(local_client.PLUGIN);(plugin/'package.json').write_text('{"type":"module"}')
            with patch.object(private_session,'configured_settings',return_value={'plugins':[str(plugin)]}),patch.object(private_session,'configured_cli',return_value={}):
                env=private_session.environment(root,'http://127.0.0.1:'+str(server.server_port),'GENERATED-BOUND','fixture',root)
            run=subprocess.run([str(private_session.BINARY),'run','--standalone','--log-level','none','Respond briefly to this generated test.'],cwd=root,env=env,text=True,capture_output=True,timeout=20)
            self.assertEqual(run.returncode,0,run.stderr[-2000:])
            self.assertIn('GENERATED-PRIVATE-OK',run.stdout)
            self.assertGreater(len(bodies),0)
            self.assertEqual(headers[0].get('Authorization'),'Bearer GENERATED-BOUND')
            self.assertTrue(any(key.lower()=='x-agent-client' for key in headers[0]))
            self.assertEqual(list(root.rglob('*.db')),[])
            self.assertFalse((root/'data/opencode/log/opencode.log').read_bytes())
