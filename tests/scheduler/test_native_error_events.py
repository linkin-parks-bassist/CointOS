from unittest.mock import patch
import io,json,sqlite3
import pytest
from cointos_scheduler import store,native_events,worker,model


def setup(tmp_path,**extra):
 root=store.initialize(tmp_path)
 inst={'id':'coin','state':'idle','backend':'local','session':'ses_1',**extra}
 with store.transaction(root) as db:store.put(db,'instances','coin',inst)
 return root,inst


def test_provider_body_size_rejection_exhausts_and_allows_a_successor(tmp_path):
 root,inst=setup(tmp_path)
 # OpenCode reports a gateway 413 as provider.invalid-request with the plain-text body.
 error={'message':'Provider request failed with HTTP 413: Request Entity Too Large',
        'response':{'body':'Request Entity Too Large\n'},'status':413,
        'type':'provider.invalid-request'}
 with store.transaction(root) as db:
  assert native_events.failure(db,inst,error)
  current=store.require(db,'instances','coin')
  assert current['state']=='exhausted'
  # A blocked-but-unexhausted execution can never replay the same oversized body.
  assert not current.get('inference_blocked')
  events=store.events(db,'coin')
  assert sum(e['kind']=='context.exhausted' for e in events)==1
  assert sum(e['kind']=='instance.exhausted' for e in events)==1
  assert not any(e['kind']=='inference.failed' and e['data'].get('reason')=='invalid_request'
                 for e in events)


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


@pytest.mark.parametrize('state', ['running', 'interrupted'])
def test_leased_refusal_observation_leaves_retry_to_worker(tmp_path, state):
 root,inst=setup(tmp_path,active_request='input',credential_lease={'id':'fixture'})
 with store.transaction(root) as db:
  store.put(db,'requests','input',{'id':'input','instance':'coin','state':state})
  native_events.failure(db,inst,{'type':'provider.auth','message':'Authentication refused: fixture'},request='input')
  current=store.require(db,'instances','coin')
  pending=store.require(db,'requests','input')
  assert not current.get('inference_blocked')
  assert pending['state']==state
  assert pending['inference_failure']=='access_refused'
  assert [e['kind'] for e in store.events(db,'coin')]==['credential.renewal_needed']


def test_terminal_refusal_after_identical_gateway_rejection_exhausts_once(tmp_path):
 root,inst=setup(tmp_path,state='running',active_request='input')
 error={'code':'context_length_exceeded'}
 with store.transaction(root) as db:
  store.put(db,'requests','input',{'id':'input','instance':'coin','state':'running'})
  assert native_events.failure(db,inst,error,request='input',terminal=False,native_type='gateway.context_rejected')
  assert store.require(db,'instances','coin')['state']=='running'
  assert native_events.failure(db,inst,error,request='input')
  assert not native_events.failure(db,inst,error,request='input')
  native_events.exhaust(db,'coin','input',transcript_available=True)
  assert store.require(db,'instances','coin')['state']=='exhausted'
  assert store.require(db,'requests','input')['state']=='exhausted'
  for kind in ('context.exhausted','instance.exhausted','request.exhausted'):
   assert sum(e['kind']==kind for e in store.events(db,'coin'))==1


@pytest.mark.parametrize('with_id',[True,False])
def test_native_batch_refusal_in_idle_history_exhausts_instead_of_resuming(with_id):
 request={'id':'input','recovery':True,'text':'work'}
 user={'type':'user','text':'work'}
 if with_id:user['id']=worker.request_message_id(request['id'])
 error={'message':'native control: qwen4_serve: native batch tokens or context'}
 messages=[user,{'type':'idle','error':error},{'type':'idle'}]
 assert worker.reconcile_native_request(messages,request)[0]=='exhausted'
 messages.insert(1,{'type':'assistant','finish':'stop'})
 assert worker.reconcile_native_request(messages,request)[0]=='exhausted'
 if with_id:
  assert worker.reconcile_native_request(messages+[{'type':'user','id':'later'}],request)[0]=='exhausted'
 messages.append({'type':'assistant','finish':'stop','text':'recovered'})
 assert worker.reconcile_native_request(messages,request)[0]=='complete'


def test_idle_error_survives_following_success_receipt_but_not_new_assistant():
 error={'type':'provider.auth','message':'Authentication refused: fixture'}
 messages=[{'type':'user'},{'type':'assistant','finish':'stop'},
           {'type':'idle','error':error},{'type':'idle'}]
 assert worker.native_turn_error(messages)==error
 assert worker.interrupted(messages)
 messages.append({'type':'assistant','finish':'stop'})
 assert worker.native_turn_error(messages) is None
 assert not worker.interrupted(messages)


def test_leased_refusal_at_retry_limit_is_still_gated(tmp_path):
 root,inst=setup(tmp_path,active_request='input',credential_lease={'id':'fixture'})
 with store.transaction(root) as db:
  store.put(db,'requests','input',{'id':'input','instance':'coin','state':'interrupted',
                                  'credential_refresh_attempts':2})
  native_events.failure(db,inst,{'type':'provider.auth','message':'Authentication refused: fixture'},request='input')
  assert store.require(db,'instances','coin')['inference_blocked']
  assert store.require(db,'requests','input')['state']=='failed'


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
  progress=store.get(db,'native_progress','coin')
  assert progress.pop('at') > 0
  assert progress=={'session':'ses_1','request':'input-1','event':'delta-1'}
  assert not any(e['kind']=='output' for e in store.events(db,'coin'))


def test_observer_survives_a_locked_store_and_keeps_recording_stream_receipts(tmp_path):
 # Incident health_f99f972ca9240d410b357aa2: an uncaught lock in the observer
 # ended native progress observation for the rest of worker life, so a long
 # productive turn looked silent to check_hanging_requests.
 root,inst=setup(tmp_path,active_request='input-1')
 events=[{'id':'delta-lock','type':'session.reasoning.delta','data':{'sessionID':'ses_1','delta':'first'}},
         {'id':'delta-after-lock','type':'session.reasoning.delta','data':{'sessionID':'ses_1','delta':'second'}}]
 body=(''.join('data: '+json.dumps(e)+'\n' for e in events)).encode()
 real=worker.store.transaction
 calls=[]
 def flaky(root):
  calls.append(root)
  if len(calls)==1:
   raise sqlite3.OperationalError('database is locked')
  return real(root)
 with patch.object(worker.store,'transaction',side_effect=flaky), \
      patch.object(worker.time,'sleep',return_value=None), \
      patch.object(worker.inference_health.time,'time',side_effect=iter(range(100,200))), \
      patch.object(worker.urllib.request,'urlopen',return_value=io.BytesIO(body)):
  worker.observe(root,'coin','http://fixture','password')
 assert len(calls)>1
 with store.connect(root) as db:
  receipt=store.get(db,'native_progress','coin')
  assert receipt['event']=='delta-after-lock'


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


def test_deliberate_abort_is_not_promoted_to_inference_failure(tmp_path):
 root,inst=setup(tmp_path)
 event={'id':'abort-1','type':'session.error',
        'data':{'sessionID':'ses_1','error':{'type':'aborted','message':'Step interrupted'}}}
 with patch.object(worker.urllib.request,'urlopen',return_value=io.BytesIO(('data: '+json.dumps(event)+'\n').encode())):
  worker.observe(root,'coin','http://fixture','password')
 with store.connect(root) as db:
  assert not any(e['kind'] in ('native.error','inference.failed') for e in store.events(db,'coin'))
  assert store.get(db,'backend_health','local') is None


@pytest.mark.parametrize('state',['running','paused'])
def test_lifecycle_instance_unavailable_is_not_promoted(tmp_path,state):
 root,inst=setup(tmp_path,state=state,active_request='input')
 with store.transaction(root) as db:
  store.put(db,'requests','input',{'id':'input','instance':'coin','state':'interrupted','retry_at':123})
  assert native_events.failure(db,inst,{'type':'provider.auth','status':403,
    'message':'Provider request failed with HTTP 403: instance is unavailable'},request='input') is False
  current=store.require(db,'instances','coin')
  assert not current.get('inference_blocked')
  assert current['state']==state
  pending=store.require(db,'requests','input')
  assert pending['state']=='interrupted' and pending.get('retry_at')==123
  assert not any(e['kind'] in ('native.error','inference.failed') for e in store.events(db,'coin'))
  assert store.get(db,'backend_health','local') is None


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


def test_explicit_recovery_can_continue_after_credentials_are_repaired():
 messages=[{'type':'user','text':'work'}, {'type':'assistant',
            'error':{'message':'This ChatGPT sign-in has expired or was revoked. Connect again.'}}]
 event={'type':'session.execution.succeeded','data':{'sessionID':'ses_1'}}
 stream=io.BytesIO(('data: {}\n'+'data: '+json.dumps(event)+'\n').encode())
 with patch.object(worker,'history',return_value=messages), patch.object(worker,'native') as native, \
      patch.object(worker.urllib.request,'urlopen',return_value=stream):
  worker.recover('http://fixture','password','ses_1')
  native.assert_called_once()


def test_recovery_preserves_provider_failure_category():
 from cointos_scheduler import inference_health
 event={'type':'session.execution.failed','data':{'sessionID':'ses_1',
        'error':{'message':'OAuth invalid_grant: refresh_token_reused'}}}
 stream=io.BytesIO(('data: {}\n'+'data: '+json.dumps(event)+'\n').encode())
 with patch.object(worker,'history',return_value=[{'type':'user','text':'work'}]), \
      patch.object(worker,'native'), patch.object(worker.urllib.request,'urlopen',return_value=stream):
  with pytest.raises(RuntimeError) as caught:
   worker.recover('http://fixture','password','ses_1')
  assert inference_health.category(caught.value)=='access_refused'


def test_recovery_reports_a_deliberate_interruption_as_cancelled_not_a_backend_failure():
 from cointos_scheduler import inference_health
 event={'type':'session.execution.interrupted','data':{'sessionID':'ses_1','reason':'user'}}
 stream=io.BytesIO(('data: {}\n'+'data: '+json.dumps(event)+'\n').encode())
 with patch.object(worker,'history',return_value=[{'type':'user','text':'work'}]), \
      patch.object(worker,'native'), patch.object(worker.urllib.request,'urlopen',return_value=stream):
  with pytest.raises(RuntimeError) as caught:
   worker.recover('http://fixture','password','ses_1')
  assert inference_health.category(caught.value)=='interrupted'
  # The retained-work reason survives for the operator and the retry path.
  assert 'retained work will retry' in str(caught.value)
  assert 'user' in str(caught.value)


@pytest.mark.parametrize('state',['idle','running','paused'])
def test_native_auth_failure_gates_retry_even_without_useful_wait_error(tmp_path,state):
 root,inst=setup(tmp_path,state=state)
 with store.transaction(root) as db:
  store.put(db,'requests','input',{'id':'input','instance':'coin','state':'running','retry_at':123})
  native_events.failure(db,inst,{'message':'OAuth refresh_token_reused'},request='input')
  current=store.require(db,'instances','coin')
  assert current['inference_blocked']
  assert current['state']==('paused' if state=='paused' else 'failed')
  pending=store.require(db,'requests','input')
  assert pending['state']=='failed' and 'retry_at' not in pending
  assert store.require(db,'backend_health','local')['reason']=='access_refused'


@pytest.mark.parametrize('state',['idle','running','paused','stopped'])
def test_provider_schema_failure_gates_retained_retry_and_preserves_holds(tmp_path,state):
 root,inst=setup(tmp_path,state=state)
 error={'type':'provider.invalid-request','status':400,
        'message':"type has to be either 'image_url' or 'text'"}
 with store.transaction(root) as db:
  store.put(db,'requests','input',{'id':'input','instance':'coin','state':'running','retry_at':123})
  native_events.failure(db,inst,error,request='input')
  current=store.require(db,'instances','coin')
  assert current['state']==(state if state in ('paused','stopped') else 'failed')
  if state!='stopped':
   assert current['inference_blocked']
   pending=store.require(db,'requests','input')
   assert pending['state']=='failed' and 'retry_at' not in pending
  events=store.events(db,'coin')
  assert all(e['data']['retrying'] is False for e in events if e['kind']=='inference.failed')
  assert "image_url" not in json.dumps(events)


def test_stream_log_off_bounds_writes_and_preserves_health(tmp_path):
 from cointos import health_sidecar
 root,inst=setup(tmp_path,active_request='input-1',lifetime='job')
 with store.transaction(root) as db:
  store.configure_stream_log(db,False)
  store.put(db,'requests','input-1',{'instance':'coin','state':'running','started_at':100})
  store.put(db,'requests','input-2',{'instance':'coin','state':'queued','created_at':200})
 with patch.object(worker.time,'time',return_value=1000):
  for i in range(10):
   worker.apply_native_event(root,'coin','ses_1',{'id':str(i),'type':'session.text.delta',
     'data':{'sessionID':'ses_1','delta':'secret'}})
 with store.transaction(root) as db:
  assert store.get(db,'native_progress','coin')['event']=='0'
  assert not store.events(db,'coin')
 path=root/'state.sqlite3'
 assert not health_sidecar.check_hanging_requests(path,now=1100,max_age_seconds=300)
 assert len(health_sidecar.check_hanging_requests(path,now=1400,max_age_seconds=300))==2
 with store.transaction(root) as db:
  store.put(db,'inference','inf',{'instance':'coin','state':'running','progress_at':1399})
 assert not health_sidecar.check_hanging_requests(path,now=1400,max_age_seconds=300)
 with store.transaction(root) as db:
  for kind in ('session.result','session.idle','session.inbox.delivered','session.error','session.tool.called','session.tool.success'):
   store.emit(db,'coin','output',{'output':{'type':kind,'data':{'id':'tool','input':{'timeout':400000,'command':'secret'}}}})
  events=store.events(db,'coin')
  assert len(events)==6
  assert 'secret' not in str(events[-2:])
  assert health_sidecar._open_tool_call(db,'coin',since=0) is None


def test_observer_suppressed_delta_burst_uses_one_writer(tmp_path):
    root, _ = setup(tmp_path, active_request='one')
    with store.transaction(root) as db:
        store.configure_stream_log(db, False)
    frames = [dict(id=str(n), type='session.text.delta', data=dict(sessionID='ses_1', delta='a'))
              for n in range(100)]
    response = io.BytesIO(b''.join(b'data: ' + json.dumps(frame).encode() + b'\n' for frame in frames))
    with patch.object(worker.urllib.request, 'urlopen', return_value=response), \
            patch.object(worker.time, 'time', return_value=1000), \
            patch.object(store, 'transaction', wraps=store.transaction) as writes:
        worker.observe(root, 'coin', 'http://fixture', 'fixture', 'ses_1')
        assert writes.call_count == 1
    from contextlib import closing
    with closing(store.reader(root)) as db, patch.object(worker.time, 'time', return_value=1000):
        cache = {}
        assert worker._recent_delta(db, 'coin', frames[0], cache)
        with store.transaction(root) as writer:
            current = store.require(writer, 'instances', 'coin')
            current['active_request'] = 'two'
            store.put(writer, 'instances', 'coin', current)
        assert not worker._recent_delta(db, 'coin', frames[1], cache)
        worker.apply_native_event(root, 'coin', 'ses_1', {**frames[0], 'id': 'new'})
        assert worker._recent_delta(db, 'coin', frames[2], cache)
        with store.transaction(root) as writer:
            store.configure_stream_log(writer, True)
        assert not worker._recent_delta(db, 'coin', frames[3], cache)
