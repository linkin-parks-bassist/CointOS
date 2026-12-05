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
 elif method=='tools/list':result={'tools':[{'name':'check','description':'Generated fixture check','inputSchema':{'type':'object','properties':{},'additionalProperties':False}}]}
 elif method=='tools/call':result={'content':[{'type':'text','text':'{"ok":true}'}]}
 else:result={}
 print(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':result}),flush=True)
'''

@unittest.skipUnless(NATIVE.is_file(),'pinned native OpenCode unavailable')
class NativeHarness(unittest.TestCase):
 def test_neutral_base_preserves_codemode_and_executes_real_mcp_round(self):
  payloads=[]
  class Provider(BaseHTTPRequestHandler):
   def log_message(self,*args):pass
   def do_POST(self):
    body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));payloads.append(body)
    if any(m.get('role')=='tool' for m in body['messages']):
     delta={'role':'assistant','content':'Generated fixture complete.'};reason='stop'
    else:
     code='const found = await search({query: "generated check"}); if (!found.items.some(x => x.path.includes("generated.check"))) throw new Error("generated tool was not discoverable"); return await tools.generated.check({})'
     delta={'role':'assistant','reasoning_content':'GENERATED_PRIOR_DECISION_MARKER','tool_calls':[{'index':0,'id':'generated_call','type':'function','function':{'name':'execute','arguments':json.dumps({'code':code})}}]};reason='tool_calls'
    chunk={'id':'generated','object':'chat.completion.chunk','created':1,'model':'default','choices':[{'index':0,'delta':delta,'finish_reason':None}]}
    end={**chunk,'choices':[{'index':0,'delta':{},'finish_reason':reason}]}
    raw=('data: '+json.dumps(chunk)+'\n\ndata: '+json.dumps(end)+'\n\ndata: [DONE]\n\n').encode()
    self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
  provider=ThreadingHTTPServer(('127.0.0.1',0),Provider);threading.Thread(target=provider.serve_forever,kwargs={'poll_interval': 0.01},daemon=True).start()
  self.addCleanup(provider.server_close);self.addCleanup(provider.shutdown)
  with tempfile.TemporaryDirectory(prefix='generated-native-harness-') as temp:
   root=Path(temp);(root/'mcp.py').write_text(MCP)
   with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
   instance={'station':{'directory':temp,'tools':[],'mcp':{'generated':{'type':'local','command':[sys.executable,str(root/'mcp.py')],'timeout':{'execution':2147483647}}}},'backend':'fixture'}
   config={'backends':{'fixture':{'context':32768,'output':1024}}}
   settings=worker.settings(instance,'http://127.0.0.1:'+str(provider.server_port),'generated-key',config)
   (root/'opencode.json').write_text(json.dumps(settings));(root/'models.json').write_text('{}')
   env={**os.environ,'OPENCODE_CONFIG':str(root/'opencode.json'),'OPENCODE_PASSWORD':'generated-password','OPENCODE_DISABLE_MODELS_FETCH':'1','OPENCODE_MODELS_PATH':str(root/'models.json'),'OPENCODE_CONFIG_PROJECT_DISABLE':'1'}
   for key in ('DATA','CONFIG','STATE','CACHE'):env['XDG_'+key+'_HOME']=str(root/key.lower())
   process=subprocess.Popen([str(NATIVE),'serve','--hostname','127.0.0.1','--port',str(port)],cwd=root,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
   def api(path,body=None):
    request=urllib.request.Request('http://127.0.0.1:'+str(port)+path,None if body is None else json.dumps(body).encode(),{'Authorization':'Basic '+base64.b64encode(b'opencode:generated-password').decode(),'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=10) as response:
     raw=response.read();return json.loads(raw) if raw else None
   try:
    for _ in range(100):
     try:api('/api/info');break
     except OSError:time.sleep(.05)
    schema=api('/openapi.json')
    session=api('/api/session',{'title':'Generated harness fixture','location':{'directory':temp},'agent':'build'})['data']['id']
    api('/api/session/'+session+'/prompt',{'text':'Use the generated check tool, then finish.','resume':True})
    api('/api/experimental/session/'+session+'/wait',{})
    self.assertEqual(len(payloads),2)
    system='\n'.join(str(m.get('content','')) for m in payloads[0]['messages'] if m['role'] in ('system','developer'))
    self.assertIn(worker.NATIVE_HARNESS.strip(),system)
    self.assertNotIn('You are an AI agent running in OpenCode,',system)
    self.assertIn('Code Mode tools',system);self.assertIn('generated',system)
    self.assertIn('search(',system)  # Releases may expose a partial namespace catalog; discovery is exercised above.
    self.assertIn('execute',[tool['function']['name'] for tool in payloads[0]['tools']])
    results=[m for m in payloads[1]['messages'] if m.get('role')=='tool']
    self.assertTrue(any('true' in json.dumps(m.get('content')) for m in results))
    self.assertTrue(any(m.get('reasoning_content')=='GENERATED_PRIOR_DECISION_MARKER' for m in payloads[1]['messages'] if m.get('role')=='assistant'))
    episode_root=store.initialize(root/'episode-runtime');instance={'id':'generated-episode'}
    first={'id':'first','instance':instance['id'],'text':'Use the generated check tool, then finish.',
           'context':{'version':1,'instructions':'Frozen episode startup','history':[],'wake':'','continuation_seconds':900}}
    second={'id':'second','instance':instance['id'],'text':'Generated second event: recall completed tool work.',
            'context':{'version':1,'instructions':'Changed next-event startup','history':[{'role':'user','content':'Changed next-event history'}],'wake':'','continuation_seconds':900}}
    with store.transaction(episode_root) as db:
     store.put(db,'requests','first',first);store.put(db,'requests','second',second)
    selected,offset,_,_=service._context_episode(episode_root,instance,first,payloads[0],time.time())
    cold=context.project(payloads[0],selected,native_anchor_offset=offset)
    with store.transaction(episode_root) as db:store.emit(db,instance['id'],'request.complete',{'id':'first'})
    api('/api/session/'+session+'/prompt',{'text':second['text'],'resume':True})
    api('/api/experimental/session/'+session+'/wait',{})
    selected,offset,_,_=service._context_episode(episode_root,dict(instance),second,payloads[-1],time.time())
    warm=context.project(payloads[-1],selected,native_anchor_offset=offset)
    self.assertEqual(selected['id'],'first')
    self.assertTrue(any(m.get('role')=='tool' for m in warm['messages']))
    self.assertEqual(warm['runtime_prefix_messages'],cold['runtime_prefix_messages'])
    self.assertEqual(warm['messages'][:warm['runtime_prefix_messages']],cold['messages'][:cold['runtime_prefix_messages']])
    self.assertNotIn({'role':'system','content':'Changed next-event startup'},warm['messages'])
    self.assertEqual(warm['tools'],cold['tools'])
    self.assertEqual(api('/api/session/'+session)['data']['id'],session)
   finally:process.terminate();process.wait(timeout=10)
