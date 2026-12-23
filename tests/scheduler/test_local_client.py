"""Generated provider migration and ordinary and private OpenCode defaults."""
import pytest
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
import pty
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from cointos_scheduler import local_client,private_session


class LocalClient(unittest.TestCase):
    def test_fresh_tui_precreation_preserves_launch_model_override(self):
        launcher=Path(__file__).resolve().parents[2]/'scripts/dictation/opencode'
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            binary=root/'.opencode/bin/opencode'
            binary.parent.mkdir(parents=True)
            binary.write_text("""#!/bin/sh
printf '%s\\n' "$OPENCODE_CONFIG_CONTENT" >> "$HOME/overrides"
if [ "$1" = api ]; then
    printf '{"data":%s}\\n' "$6"
else
    printf '%s\\n' "$@" > "$HOME/args"
fi
""")
            binary.chmod(0o700)
            override='{"model":"fixture/chosen"}'
            master,slave=pty.openpty()
            try:
                subprocess.run(['sh',str(launcher)],cwd=root,stdin=slave,stdout=slave,
                               env={'HOME':temp,'PATH':os.environ['PATH'],
                                    'OPENCODE_CONFIG_CONTENT':override},check=True,timeout=10)
            finally:
                os.close(slave)
                os.close(master)
            self.assertEqual((root/'overrides').read_text().splitlines(),[override,override])
            self.assertRegex((root/'args').read_text(),r'^--standalone\n--session\nses_[a-f0-9]{32}\n$')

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

    def generated_provider(self):
        headers=[];bodies=[]
        class Provider(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                headers.append(dict(self.headers));bodies.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                delta={'id':'generated','object':'chat.completion.chunk','created':1,'model':'default',
                       'choices':[{'index':0,'delta':{'role':'assistant','content':'GENERATED-CLIENT-OK'},'finish_reason':None}]}
                end={**delta,'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}
                raw=('data: '+json.dumps(delta)+'\n\ndata: '+json.dumps(end)+'\n\ndata: [DONE]\n\n').encode()
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        server=ThreadingHTTPServer(('127.0.0.1',0),Provider);threading.Thread(target=server.serve_forever,kwargs={'poll_interval': 0.01},daemon=True).start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        return 'http://127.0.0.1:'+str(server.server_port),headers,bodies

    @pytest.mark.slow
    @unittest.skipUnless(private_session.BINARY.is_file(),'standard OpenCode unavailable')
    def test_ordinary_launcher_keeps_native_default_after_local_provider_install(self):
        url,headers,bodies=self.generated_provider()
        launcher=Path(__file__).resolve().parents[2]/'scripts/dictation/opencode'
        with tempfile.TemporaryDirectory(dir='/dev/shm') as temp:
            root=Path(temp)
            binary=root/'.opencode/bin/opencode'
            binary.parent.mkdir(parents=True)
            binary.symlink_to(private_session.BINARY)
            path=root/'.config/opencode2/opencode/opencode.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({
                'model':'fixture/chosen',
                'providers':{'fixture':{
                    'package':'@opencode/ai/providers/openai-compatible',
                    'settings':{'baseURL':url+'/v1','apiKey':'ORDINARY'},
                    'models':{'chosen':{'name':'Chosen fixture'}},
                }},
            }))
            (root/'token').write_text('GENERATED-ROOT')
            with patch.object(local_client.client,'call',side_effect=[
                {'local':{'location':'local'}},[],{},
            ]):
                local_client.configure(url,root,path)
            (root/'models.json').write_text('{}')
            env={'HOME':temp,'PATH':os.environ['PATH'],'TMPDIR':temp,
                 'OPENCODE_DB':':memory:','OPENCODE_MODELS_PATH':str(root/'models.json'),
                 'OPENCODE_DISABLE_MODELS_FETCH':'1','OPENCODE_DISABLE_FREE_MODELS':'1',
                 'OPENCODE_DISABLE_AUTOUPDATE':'1'}
            run=subprocess.run(['sh',str(launcher),'run','--log-level','none','Respond briefly.'],
                               cwd=root,env=env,text=True,capture_output=True,timeout=20)
            self.assertEqual(run.returncode,0,run.stderr[-2000:])
            self.assertIn('GENERATED-CLIENT-OK',run.stdout)
            self.assertEqual(headers[0].get('Authorization'),'Bearer ORDINARY')
            self.assertEqual(bodies[0]['model'],'chosen')

    @pytest.mark.slow
    @unittest.skipUnless(private_session.BINARY.is_file(),'standard OpenCode unavailable')
    def test_real_private_native_client_loads_provider_plugins_and_uses_generated_upstream(self):
        url,headers,bodies=self.generated_provider()
        with tempfile.TemporaryDirectory(prefix='cointos-private-',dir='/dev/shm') as temp:
            root=Path(temp);plugin=root/'client-plugin';plugin.mkdir();(plugin/'index.mjs').write_text(local_client.PLUGIN);(plugin/'package.json').write_text('{"type":"module"}')
            with patch.object(private_session,'configured_settings',return_value={'plugins':[str(plugin)],'model':'fixture/chosen'}),patch.object(private_session,'configured_cli',return_value={}):
                env=private_session.environment(root,url,'GENERATED-BOUND','fixture',root)
            run=subprocess.run([str(private_session.BINARY),'run','--standalone','--log-level','none','Respond briefly to this generated test.'],cwd=root,env=env,text=True,capture_output=True,timeout=20)
            self.assertEqual(run.returncode,0,run.stderr[-2000:])
            self.assertIn('GENERATED-CLIENT-OK',run.stdout)
            self.assertGreater(len(bodies),0)
            self.assertEqual(bodies[0]['model'],'default')
            self.assertEqual(headers[0].get('Authorization'),'Bearer GENERATED-BOUND')
            self.assertTrue(any(key.lower()=='x-agent-client' for key in headers[0]))
            self.assertEqual(list(root.rglob('*.db')),[])
            self.assertFalse((root/'data/opencode/log/opencode.log').read_bytes())
