"""Actual pinned-native harness/tool round against generated providers; no GPU."""
import pytest
import base64
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from cointos_scheduler import worker,context,service,store

pytestmark = pytest.mark.slow

NATIVE=Path('/home/david/.opencode/bin/opencode')
MCP='''import json,sys
for line in sys.stdin:
 r=json.loads(line)
 if 'id' not in r:continue
 method=r['method']
 if method=='initialize':result={'protocolVersion':r['params']['protocolVersion'],'capabilities':{'tools':{}},'serverInfo':{'name':'generated','version':'1'}}
 elif method=='tools/list':result={'tools':[{'name':'wait_for_events','description':'Generated fixture check','inputSchema':{'type':'object','properties':{},'additionalProperties':False}}]}
 elif method=='tools/call':
  import pathlib,time
  pathlib.Path('waiting').touch()
  while not pathlib.Path('release').exists():time.sleep(.01)
  result={'content':[]}
 else:result={}
 print(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':result}),flush=True)
'''

@unittest.skipUnless(NATIVE.is_file(),'pinned native OpenCode unavailable')
class NativeBlockingWait(unittest.TestCase):
 def test_wait_suspends_native_until_event_is_admitted(self):
  payloads=[]
  class Provider(BaseHTTPRequestHandler):
   def log_message(self,*args):pass
   def do_POST(self):
    body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));payloads.append(body)
    if any(m.get('role')=='tool' for m in body['messages']):
     delta={'role':'assistant','content':'Generated fixture complete.'};reason='stop'
    else:
     code='return await tools.generated.wait_for_events({})'
     delta={'role':'assistant','tool_calls':[{'index':0,'id':'generated_call','type':'function','function':{'name':'execute','arguments':json.dumps({'code':code})}}]};reason='tool_calls'
    chunk={'id':'generated','object':'chat.completion.chunk','created':1,'model':'default','choices':[{'index':0,'delta':delta,'finish_reason':None}]}
    end={**chunk,'choices':[{'index':0,'delta':{},'finish_reason':reason}]}
    raw=('data: '+json.dumps(chunk)+'\n\ndata: '+json.dumps(end)+'\n\ndata: [DONE]\n\n').encode()
    self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
  provider=ThreadingHTTPServer(('127.0.0.1',0),Provider);threading.Thread(target=provider.serve_forever,kwargs={'poll_interval': 0.01},daemon=True).start()
  self.addCleanup(provider.server_close);self.addCleanup(provider.shutdown)
  with tempfile.TemporaryDirectory(prefix='generated-native-harness-') as temp:
   root=Path(temp);(root/'mcp.py').write_text(MCP)
   with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
   instance={'station':{'directory':temp,'tools':[],'mcp':{'generated':{'type':'local','command':[sys.executable,str(root/'mcp.py')]}}},'backend':'fixture'}
   config={'backends':{'fixture':{'context':32768,'output':1024}}}
   settings=worker.settings(instance,'http://127.0.0.1:'+str(provider.server_port),'generated-key',config)
   (root/'opencode.json').write_text(json.dumps(settings));(root/'models.json').write_text('{}')
   env={**os.environ,'OPENCODE_CONFIG':str(root/'opencode.json'),'OPENCODE_PASSWORD':'generated-password','OPENCODE_DISABLE_MODELS_FETCH':'1','OPENCODE_MODELS_PATH':str(root/'models.json'),'OPENCODE_CONFIG_PROJECT_DISABLE':'1'}
   for key in ('DATA','CONFIG','STATE','CACHE'):env['XDG_'+key+'_HOME']=str(root/key.lower())
   process=subprocess.Popen([str(NATIVE),'serve','--hostname','127.0.0.1','--port',str(port)],cwd=root,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
   def api(path,body=None,method=None):
    request=urllib.request.Request('http://127.0.0.1:'+str(port)+path,None if body is None else json.dumps(body).encode(),{'Authorization':'Basic '+base64.b64encode(b'opencode:generated-password').decode(),'Content-Type':'application/json'},method=method)
    with urllib.request.urlopen(request,timeout=10) as response:
     raw=response.read();return json.loads(raw) if raw else None
   try:
    for _ in range(100):
     try:api('/api/info');break
     except OSError:time.sleep(.05)
    schema=api('/openapi.json')
    mcp_config={**instance['station']['mcp']['generated'],'timeout':{'execution':2147483647}}
    added=api('/api/experimental/mcp/generated',{'config':mcp_config},method='PUT')
    api('/api/experimental/mcp/generated/disconnect',{})
    disconnected=api('/api/mcp')['data']
    self.assertTrue(any(item['name']=='generated' for item in disconnected))
    api('/api/experimental/mcp/generated/connect',{})
    api('/api/experimental/mcp/runtime-only',{'config':mcp_config},method='PUT')
    for server in ('generated','runtime-only'):
     api('/api/experimental/mcp/'+server,{'config':mcp_config},method='PUT')
     api('/api/experimental/mcp/'+server+'/disconnect',{})
     api('/api/experimental/mcp/'+server+'/connect',{})
    here=api('/api/mcp')['data']
    self.assertEqual({item['name'] for item in here},{'generated','runtime-only'})
    other=root/'other';other.mkdir()
    elsewhere=api('/api/mcp?location%5Bdirectory%5D='+str(other))['data']
    self.assertIn('runtime-only',[item['name'] for item in here])
    self.assertNotIn('runtime-only',[item['name'] for item in elsewhere])
    original=api('/api/mcp')['data']
    self.assertIn('runtime-only',[item['name'] for item in original])

    session=api('/api/session',{'title':'Generated harness fixture','location':{'directory':temp},'agent':'build'})['data']['id']
    api('/api/session/'+session+'/prompt',{'text':'Use the generated check tool, then finish.','resume':True})
    for _ in range(200):
     if (root/'waiting').exists():break
     time.sleep(.01)
    self.assertTrue((root/'waiting').exists())
    time.sleep(.1)
    self.assertEqual(len(payloads),1)
    api('/api/session/'+session+'/prompt',{'id':worker.request_message_id('generated-new-event'),'text':'Generated new event arrived while waiting.','resume':True,'delivery':'steer'})
    self.assertEqual(len(payloads),1)
    (root/'release').touch()
    api('/api/experimental/session/'+session+'/wait',{})
    self.assertEqual(len(payloads),2)
    connected=api('/api/mcp')['data']
    self.assertTrue(any(item['name']=='generated' and item['status']['status']=='connected' for item in connected))
    self.assertTrue(any('Generated new event arrived' in json.dumps(m) for m in payloads[-1]['messages']))
    system='\n'.join(str(m.get('content','')) for m in payloads[0]['messages'] if m['role'] in ('system','developer'))
    self.assertIn(worker.NATIVE_HARNESS.strip(),system)
    self.assertNotIn('You are an AI agent running in OpenCode,',system)
    self.assertIn('Code Mode tools',system);self.assertIn('generated (1 tool',system);self.assertIn('search(',system)
    self.assertIn('execute',[tool['function']['name'] for tool in payloads[0]['tools']])
    results=[m for m in payloads[1]['messages'] if m.get('role')=='tool']
    self.assertTrue(results)
   finally:process.terminate();process.wait(timeout=10)
