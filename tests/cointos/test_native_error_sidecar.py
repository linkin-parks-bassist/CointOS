import io,json,threading,time
from unittest.mock import patch
from cointos import health_sidecar as health
from cointos_scheduler import store
import pytest


def sidecar(tmp_path):
 runtime=store.initialize(tmp_path/'runtime')
 with patch.object(health,'_list_diag_scopes',return_value=set()):
  return health.HealthSidecar(state_dir=tmp_path/'health',runtime_db=runtime/'state.sqlite3')


def test_native_errors_wake_diagnostics_without_private_payload_and_replay_once(tmp_path):
 agent=sidecar(tmp_path)
 event={'seq':7,'kind':'native.error','owner':'coin','data':{'reason':'context_limit','error':'PRIVATE-CANARY'}}
 with patch.object(agent,'emit') as emit:
  agent.handle_runtime_event(event)
  agent.handle_runtime_event(event)
  emit.assert_called_once()
  assert emit.call_args.args[0]=='inference.failure'
  assert 'PRIVATE-CANARY' not in repr(emit.call_args)
 restarted=sidecar(tmp_path)
 assert restarted._state['runtime_cursor']==7
 with patch.object(restarted,'emit') as emit:
  restarted.handle_runtime_event(event)
  emit.assert_not_called()


def test_one_terminal_failure_emits_once_across_its_lifecycle_facts(tmp_path):
 agent=sidecar(tmp_path)
 facts=[
  {'seq':11,'kind':'inference.failed','owner':'coin','data':{'reason':'context_limit'}},
  {'seq':12,'kind':'context.exhausted','owner':'coin','data':{'reason':'context_limit'}},
 ]
 with patch.object(agent,'emit') as emit:
  for event in facts:agent.handle_runtime_event(event)
  emit.assert_called_once()
  assert emit.call_args.args[2]=='high'
 # A different instance is a different failure and still alerts.
 with patch.object(agent,'emit') as emit:
  agent.handle_runtime_event({'seq':13,'kind':'context.exhausted','owner':'other','data':{'reason':'context_limit'}})
  emit.assert_called_once()


def test_duplicate_suppression_expires(tmp_path):
 agent=sidecar(tmp_path)
 event={'seq':21,'kind':'inference.failed','owner':'coin','data':{'reason':'context_limit'}}
 first=time.time()
 with patch.object(health.time,'time',return_value=first),patch.object(agent,'emit') as emit:
  agent.handle_runtime_event(event)
  emit.assert_called_once()
 with patch.object(health.time,'time',return_value=first+health.RUNTIME_FAILURE_SUPPRESS_SECONDS+1),patch.object(agent,'emit') as emit:
  agent.handle_runtime_event({'seq':22,'kind':'context.exhausted','owner':'coin','data':{'reason':'context_limit'}})
  emit.assert_called_once()


def test_native_failure_sse_uses_supported_endpoint_and_durable_cursor(tmp_path):
 agent=sidecar(tmp_path);stop=threading.Event()
 event={'seq':9,'kind':'inference.failed','owner':'coin','data':{'reason':'model_unavailable'}}
 class Response(io.BytesIO):
  def __exit__(self,*args):stop.set();return super().__exit__(*args)
 def stream(req,**kwargs):
  assert '/events?follow=1&channel=lifecycle&after=0' in req.full_url
  return Response(('data: '+json.dumps(event)+'\n').encode())
 with patch.object(health,'STOP_EVENT',stop),patch.object(health,'_read_token',return_value='fixture'),patch.object(health.urllib.request,'urlopen',side_effect=stream),patch.object(agent,'emit') as emit:
  agent.watch_runtime_sse()
  emit.assert_called_once()
 assert agent._state['runtime_cursor']==9


@pytest.mark.parametrize('reason',['access_refused','invalid_request'])
def test_final_failure_defers_to_diagnostic_responder_without_a_template(tmp_path,reason):
 agent=sidecar(tmp_path)
 early={'seq':1,'kind':'native.error','owner':'child','data':{'reason':reason}}
 final={'seq':2,'kind':'request.failed','owner':'child','data':{
   'id':'input','reason':reason,'backend':'openai/fixture','retrying':False,'error':'PRIVATE-CANARY'}}
 with patch.object(agent,'emit') as emit,patch.object(health,'send_telegram') as notify:
  agent.handle_runtime_event(early)
  agent.handle_runtime_event(final)
  agent.handle_runtime_event(final)
  # The operator accepts only agent-written reports: the sidecar emits the
  # durable failure fact exactly once and never sends a canned template.
  emit.assert_called_once()
  notify.assert_not_called()
  assert 'PRIVATE-CANARY' not in repr(emit.call_args)
 assert agent._state['runtime_cursor']==2


def test_terminal_failure_cursor_advances_without_a_template_send(tmp_path):
 agent=sidecar(tmp_path)
 final={'seq':2,'kind':'request.failed','owner':'child','data':{'reason':'access_refused','retrying':False}}
 with patch.object(agent,'emit'),patch.object(health,'send_telegram') as notify:
  agent.handle_runtime_event(final)
  agent.handle_runtime_event(final)
  notify.assert_not_called()
 assert agent._state['runtime_cursor']==2


def test_crash_loop_reaches_sidecar_once_with_retry_counts(tmp_path):
 agent=sidecar(tmp_path)
 event={'seq':31,'kind':'daemon.crash_loop','owner':'child','data':{
  'reason':'worker_crash_loop','failures':3,'limit':3,'retrying':False,'error':'PRIVATE-CANARY'}}
 with patch.object(agent,'emit') as emit,patch.object(health,'send_telegram') as notify:
  agent.handle_runtime_event(event)
  agent.handle_runtime_event(event)
  emit.assert_called_once()
  details=emit.call_args.args[4]
  assert details['kind']=='daemon.crash_loop'
  assert details['failures']==details['limit']==3
  assert 'PRIVATE-CANARY' not in repr(emit.call_args)
  notify.assert_not_called()
 restarted=sidecar(tmp_path)
 with patch.object(restarted,'emit') as emit:
  restarted.handle_runtime_event(event)
  emit.assert_not_called()


def test_inference_error_alerts_on_non_transient_or_repeated_retries_only(tmp_path):
 agent=sidecar(tmp_path)
 # Early transient retries (failures 1 and 2) stay silent so normal recovery completes quietly.
 t1={'seq':40,'kind':'inference.error','owner':'amateur','data':{
  'backend':'local','reason':'inference_error','transient':True,'retrying':True,'failures':1}}
 t2={'seq':41,'kind':'inference.error','owner':'amateur','data':{
  'backend':'local','reason':'inference_error','transient':True,'retrying':True,'failures':2}}
 # Sustained transient retry loop (failures >= 3) alerts.
 t3={'seq':42,'kind':'inference.error','owner':'amateur','data':{
  'backend':'local','reason':'inference_error','transient':True,'retrying':False,'failures':3}}
 # Any non-transient refusal alerts immediately on failure 1 regardless of wording.
 nt={'seq':43,'kind':'inference.error','owner':'other','data':{
  'backend':'local','reason':'invalid_request','transient':False,'retrying':False,'failures':1}}
 with patch.object(agent,'emit') as emit:
  agent.handle_runtime_event(t1)
  agent.handle_runtime_event(t2)
  emit.assert_not_called()
  agent.handle_runtime_event(t3)
  assert emit.call_count == 1
  assert emit.call_args.args[1] == 'amateur'
  assert emit.call_args.args[4]['kind'] == 'inference.error'
  agent.handle_runtime_event(nt)
  assert emit.call_count == 2
  assert emit.call_args.args[1] == 'other'
  assert emit.call_args.args[4]['reason'] == 'invalid_request'
 assert agent._state['runtime_cursor'] == 43
