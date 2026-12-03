"""Stock native processes delegate refresh through supported plugin APIs only."""
import concurrent.futures
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlencode

import pytest
from cointos_scheduler import discovery, worker

pytestmark=pytest.mark.slow
NATIVE=Path.home()/'.opencode/bin/opencode'


@pytest.mark.skipif(not NATIVE.exists(),reason='stock OpenCode unavailable')
def test_two_isolated_workers_share_one_native_refresh(tmp_path):
    repository=Path(__file__).resolve().parents[2]
    processes=[]
    fixture_plugin=tmp_path/'fixture-plugin';fixture_plugin.mkdir()
    fixture_plugin.joinpath('index.mjs').write_text(Path(__file__).with_name('fixtures').joinpath('native_credentials.mjs').read_text())
    def start(name,role,url=None):
        root=tmp_path/name;root.mkdir()
        root.joinpath('models.json').write_text('{}')
        options={'role':role,'url':url,'ready':str(root/'ready'),'counter':str(root/'counter'),
                 'plugin':str(repository/'cointos_scheduler/native_credentials_plugin/index.mjs')}
        root.joinpath('opencode.json').write_text(json.dumps({'plugins':[{'package':str(fixture_plugin),'options':options}]}))
        env={key:os.environ[key] for key in ('PATH','LANG','LD_LIBRARY_PATH') if key in os.environ}
        env.update(HOME=str(root),OPENCODE_CONFIG=str(root/'opencode.json'),OPENCODE_PASSWORD='fake-password',
                   OPENCODE_DISABLE_MODELS_FETCH='1',OPENCODE_MODELS_PATH=str(root/'models.json'),
                   OPENCODE_CONFIG_PROJECT_DISABLE='1',COINTOS_SCHEDULER_INSTANCE_TOKEN='fake-worker-token')
        for key in ('DATA','CONFIG','STATE','CACHE'):env['XDG_'+key+'_HOME']=str(root/key.lower())
        with root.joinpath('server.log').open('wb') as log:
            process=subprocess.Popen([str(NATIVE),'serve','--hostname','127.0.0.1','--port','0'],cwd=root,env=env,stdout=log,stderr=log)
        processes.append(process)
        deadline=time.monotonic()+10
        native_url=None
        while time.monotonic()<deadline:
            text=root.joinpath('server.log').read_text(errors='replace')
            match=re.search(r'server listening on (http://127.0.0.1:\d+)',text)
            if match:
                native_url=match[1]
                worker.native(native_url,'fake-password','integration?'+urlencode({'directory':str(root)}))
                if root.joinpath('ready').exists():return root,native_url
            if process.poll() is not None:break
            time.sleep(.01)
        raise AssertionError('native fixture did not activate: '+root.joinpath('server.log').read_text(errors='replace')[-5000:])
    proxy=None
    try:
        source,source_url=start('source','source')
        source_db=source/'data/opencode/opencode.db'
        row=discovery._selected_row(discovery._credential_rows(source_db,'cointos-credential-fixture'),None)
        assert row is not None
        class Proxy(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                assert self.headers.get('Authorization')=='Bearer fake-worker-token'
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                value=worker.native(source_url,'fake-password','rpc/cointos.credentials/resolve?'+urlencode({'directory':str(source)}),
                    {'input':{'id':row['id'],'clientID':body['clientID']}})['output']
                raw=json.dumps(value).encode()
                self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        proxy=ThreadingHTTPServer(('127.0.0.1',0),Proxy)
        threading.Thread(target=proxy.serve_forever,kwargs={'poll_interval':.01},daemon=True).start()
        workers=[start(name,'worker',f'http://127.0.0.1:{proxy.server_port}/resolve') for name in ('first','second')]
        for root,_ in workers:
            assert discovery.sync_credential(source_db,root/'data/opencode/opencode.db','cointos-credential-fixture')
        def resolve(item):
            root,url=item
            return worker.native(url,'fake-password','rpc/fixture/resolve?'+urlencode({'directory':str(root)}),{'input':{}})['output']
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            values=list(pool.map(resolve,workers*4))
        assert all(value['access']=='fake-current-access' for value in values)
        assert json.loads((source/'counter').read_text())==1
        assert all(not (root/'counter').exists() for root,_ in workers)
        assert len({value['refresh'] for value in values})==1
    finally:
        if proxy:proxy.shutdown();proxy.server_close()
        for process in processes:
            process.terminate()
        for process in processes:
            process.wait(timeout=10)
