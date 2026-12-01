"""Pinned native MCP refresh on a generated event stream; never sends a prompt."""
import pytest
import os,sys,json,tempfile,subprocess,time,socket,threading,urllib.request,base64
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import unittest

pytestmark = pytest.mark.slow

@unittest.skipUnless(Path('/home/david/.opencode/bin/opencode').is_file(),'native OpenCode unavailable')
class NativeToolRefresh(unittest.TestCase):
 def test_connected_native_client_reloads_catalog_and_preserves_session(self):
  state={'version':'one','catalogs':[]}
  class Handler(BaseHTTPRequestHandler):
   def log_message(self,*args):pass
   def do_GET(self):
    self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
    for _ in range(100):
     if state['version']=='two':
      self.wfile.write(b'data: {"seq":1,"type":"tools.changed","payload":{}}\n\n');self.wfile.flush();return
     self.wfile.write(b': heartbeat\n\n');self.wfile.flush();time.sleep(.1)
   def do_POST(self):
    self.rfile.read(int(self.headers.get('Content-Length',0)))
    if self.path=='/tools/version':data={'version':state['version'],'seq':0}
    elif self.path=='/tools/catalog':
     names=['generated_old']+(['generated_new'] if state['version']=='two' else [])
     state['catalogs'].append(names)
     data=[{'name':name,'description':'Generated test tool','inputSchema':{'type':'object','properties':{}}} for name in names]
    else:data={}
    body=json.dumps(data).encode();self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
  http=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=http.serve_forever,kwargs={'poll_interval': 0.01},daemon=True).start()
  with tempfile.TemporaryDirectory(prefix='generated-native-mcp-refresh-') as temp:
   root=Path(temp)
   with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
   env={**os.environ,'OPENCODE_PASSWORD':'generated-password','OPENCODE_DISABLE_MODELS_FETCH':'1','PYTHONPATH':str(Path(__file__).resolve().parents[2])}
   for kind in ('DATA','CONFIG','STATE','CACHE'):env['XDG_'+kind+'_HOME']=str(root/kind.lower())
   (root/'models.json').write_text('{}');env['OPENCODE_MODELS_PATH']=str(root/'models.json')
   cfg={'autoupdate':False,'mcp':{'generated':{'type':'local','command':[sys.executable,'-m','cointos.mcp'],'environment':{'COINTOS_URL':'http://127.0.0.1:'+str(http.server_port),'COINTOS_TOKEN':'generated'}}}}
   (root/'opencode.json').write_text(json.dumps(cfg));env['OPENCODE_CONFIG']=str(root/'opencode.json')
   process=subprocess.Popen(['/home/david/.opencode/bin/opencode','serve','--hostname','127.0.0.1','--port',str(port)],cwd=root,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
   def api(path,body=None):
    q=urllib.request.Request('http://127.0.0.1:'+str(port)+path,None if body is None else json.dumps(body).encode(),{'Authorization':'Basic '+base64.b64encode(b'opencode:generated-password').decode(),'Content-Type':'application/json'})
    with urllib.request.urlopen(q,timeout=5) as response:
     data=response.read();return json.loads(data) if data else None
   try:
    for _ in range(100):
     try:api('/api/info');break
     except OSError:time.sleep(.1)
    session=api('/api/session',{'title':'Generated refresh proof','location':{'directory':temp}})
    session_id=session['data']['id']
    api('/api/mcp?location[directory]='+temp)
    for _ in range(100):
     if state['catalogs']:break
     time.sleep(.1)
    self.assertEqual(state['catalogs'],[['generated_old']])
    state['version']='two'
    for _ in range(60):
     if any('generated_new' in names for names in state['catalogs']):break
     time.sleep(.1)
  
    self.assertTrue(any('generated_new' in names for names in state['catalogs']))
    self.assertEqual(api('/api/session/'+session_id)['data']['id'],session_id)
  
   finally:process.terminate();process.wait(timeout=10)
  http.shutdown();http.server_close()
