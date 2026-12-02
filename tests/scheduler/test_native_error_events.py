from unittest.mock import patch
import io,json
import pytest
from cointos_scheduler import store,native_events,worker,model


def setup(tmp_path,**extra):
 root=store.initialize(tmp_path)
 inst={'id':'coin','state':'idle','backend':'local','session':'ses_1',**extra}
 with store.transaction(root) as db:store.put(db,'instances','coin',inst)
 return root,inst


def test_native_error_without_active_request_exhausts_and_is_replay_safe(tmp_path):
 root,inst=setup(tmp_path)
 error={'message':'engine refused this request: prompt longer than the context'}
 with store.transaction(root) as db:
  assert native_events.failure(db,inst,error)
  assert not native_events.failure(db,inst,error)
  assert store.require(db,'instances','coin')['state']=='exhausted'
  events=store.events(db,'coin')
  assert sum(e['kind']=='context.exhausted' for e in events)==1
  assert any(e['kind']=='native.error' for e in events)
  assert 'engine refused' not in json.dumps(events)


def test_observer_promotes_session_error_without_running_input(tmp_path):
 root,inst=setup(tmp_path)
 event={'id':'native-1','type':'session.error','data':{'sessionID':'ses_1','error':{'message':'prompt longer than the context'}}}
 with patch.object(worker.urllib.request,'urlopen',return_value=io.BytesIO(('data: '+json.dumps(event)+'\n').encode())):
  worker.observe(root,'coin','http://fixture','password')
 with store.connect(root) as db:
   assert any(e['kind']=='context.exhausted' for e in store.events(db,'coin'))


def test_observer_records_stream_health_without_retaining_private_output(tmp_path):
 root,inst=setup(tmp_path,active_request='input-1')
 event={'id':'delta-1','type':'session.reasoning.delta',
        'data':{'sessionID':'ses_1','delta':'PRIVATE_CANARY'}}
 with patch.object(worker.privacy,'diagnostics',return_value=False):
  with patch.object(worker.urllib.request,'urlopen',return_value=io.BytesIO(('data: '+json.dumps(event)+'\n').encode())):
   worker.observe(root,'coin','http://fixture','password')
 with store.connect(root) as db:
  assert store.get(db,'native_progress','coin')=={'session':'ses_1','request':'input-1','event':'delta-1'}
  assert not any(e['kind']=='output' for e in store.events(db,'coin'))


def test_step_context_refusal_is_typed_before_gateway_retry():
 import asyncio
 class Adapter:
  @staticmethod
  def step(*args):raise RuntimeError('HTTPException: 400: prompt longer than the context')
 with patch.object(model,'adapter',return_value=Adapter):
  with pytest.raises(model.ContextLengthExceededError):
   asyncio.run(model.step({},'owner',{},None,None))


def test_external_context_failure_does_not_replace_client_and_holds_remain(tmp_path):
 root,inst=setup(tmp_path,driver='external')
 with store.transaction(root) as db:
  native_events.failure(db,inst,{'code':'context_length_exceeded'})
  assert store.require(db,'instances','coin')['state']=='idle'
  assert not any(e['kind']=='context.exhausted' for e in store.events(db,'coin'))


@pytest.mark.parametrize('event',[
 {'id':'tool-1','type':'session.tool.failed','data':{'sessionID':'ses_1','error':{'message':'No tool named "tools" is currently available.','type':'tool.execution'}}},
 {'id':'tool-wrapped','type':'session.execution.failed','data':{'sessionID':'ses_1','error':{'message':'tool call rejected','type':'tool.execution'}}},
 {'id':'tool-2','type':'message.updated','data':{'sessionID':'ses_1','info':{'error':{'message':'tool call rejected','type':'tool.execution'}}}},
])
def test_tool_execution_failure_is_not_promoted_to_inference_failure(tmp_path,event):
 root,inst=setup(tmp_path)
 with patch.object(worker.urllib.request,'urlopen',return_value=io.BytesIO(('data: '+json.dumps(event)+'\n').encode())):
  worker.observe(root,'coin','http://fixture','password')
 with store.connect(root) as db:
  assert not any(e['kind'] in ('native.error','inference.failed') for e in store.events(db,'coin'))


def test_tool_failure_is_ignored_by_retained_drain(tmp_path):
 root,inst=setup(tmp_path)
 event={'id':'tool-1','type':'session.tool.failed','data':{'sessionID':'ses_1','error':{'message':'No tool named "tools" is currently available.','type':'tool.execution'}}}
 with store.transaction(root) as db:store.emit(db,'coin','output',{'output':event})
 native_events.drain({'root':root},0)
 with store.connect(root) as db:
  assert not any(e['kind'] in ('native.error','inference.failed') for e in store.events(db,'coin'))


@pytest.mark.parametrize('kind',['session.status','session.idle','session.execution.succeeded'])
def test_native_idle_publishes_content_free_yield_without_scheduler_input(tmp_path,kind):
 root,inst=setup(tmp_path)
 event={'id':'yield-1','type':kind,'data':{'sessionID':'ses_1','status':{'type':'idle'},'private':'never publish'}}
 with patch.object(worker.urllib.request,'urlopen',return_value=io.BytesIO(('data: '+json.dumps(event)+'\n').encode())):
  worker.observe(root,'coin','http://fixture','password')
 with store.connect(root) as db:
  events=[e for e in store.events(db,'coin') if e['kind']=='native.turn.complete']
  assert len(events)==1
  assert events[0]['data']=={'id':'yield-1'}


@pytest.mark.parametrize('state',['paused','stopped','deleted','exhausted','complete'])
def test_native_idle_preserves_operator_holds_and_terminal_states(tmp_path,state):
 root,inst=setup(tmp_path,state=state)
 with store.transaction(root) as db:
  assert not native_events.turn_complete(db,inst,{'type':'session.idle','data':{'sessionID':'ses_1'}})


def test_retained_worker_yield_is_promoted_once_and_wrong_session_ignored(tmp_path):
 root,inst=setup(tmp_path)
 event={'id':'yield-1','type':'session.execution.succeeded','data':{'sessionID':'ses_1'}}
 with store.transaction(root) as db:
  native_events.turn_complete(db,inst,event)
  store.emit(db,'coin','output',{'output':event})
  store.emit(db,'coin','output',{'output':{**event,'id':'stale','data':{'sessionID':'old'}}})
  store.emit(db,'coin','output',{'output':{**event,'id':'legacy-yield'}})
 after,_=native_events.drain({'root':root},0)
 native_events.drain({'root':root},after)
 with store.connect(root) as db:
  events=[e for e in store.events(db,'coin') if e['kind']=='native.turn.complete']
  assert len(events)==2


def test_oversized_render_is_rejected_before_select_or_prefill():
 from cointos_scheduler import control_socket
 calls=[]
 def call(config,op,**body):
  calls.append(op)
  if op=='info':return {'resident_switch':True,'identity':'fixture','context':4}
  if op=='render':return {'tokens':[1,2,3,4,5],'prompt':'generated'}
  raise AssertionError('must reject before native state or prefill')
 with patch.object(control_socket,'call',side_effect=call):
  with pytest.raises(model.ContextLengthExceededError):
   control_socket.step({'context':4},'owner',{'messages':[{'role':'user','content':'generated'}]},None)
 assert calls==['info','render']


@pytest.mark.parametrize('kind',['session.tool.failed','message.updated','session.message.updated','tool.error','unknown.error'])
def test_only_execution_failure_contracts_are_promoted(kind):
 event={'type':kind,'data':{'sessionID':'ses_1','error':{'message':'arbitrary error','type':'APIError'}}}
 assert native_events.event_failure(event)==('ses_1',None)


@pytest.mark.parametrize('kind',['session.error','session.execution.failed'])
def test_execution_failure_contracts_remain_visible(kind):
 error={'message':'provider unavailable','type':'APIError'}
 assert native_events.event_failure({'type':kind,'data':{'sessionID':'ses_1','error':error}})==('ses_1',error)
