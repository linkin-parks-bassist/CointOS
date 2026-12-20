import io,json,threading,time
from unittest.mock import patch
from cointos import health_sidecar as health
from cointos_scheduler import store
import pytest

_real_inference_engine_cold_starting = health.inference_engine_cold_starting


def sidecar(tmp_path):
 runtime=store.initialize(tmp_path/'runtime')
 with patch.object(health,'_list_diag_scopes',return_value=set()):
  return health.HealthSidecar(state_dir=tmp_path/'health',runtime_db=runtime/'state.sqlite3')


@pytest.fixture(autouse=True)
def no_live_engine_cold_start():
 # Existing tests must not depend on the host's live engine process start times.
 with patch.object(health,'inference_engine_cold_starting',return_value=False):
  yield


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
 threshold=health.RETRYABLE_LOOP_ALERT_THRESHOLD
 assert threshold > health.NON_RETRYABLE_ERROR_THRESHOLD == 1
 with patch.object(agent,'emit') as emit:
  # Transient retries below threshold stay quiet so normal recovery completes silently.
  for i in range(1, threshold):
   agent.handle_runtime_event({'seq':40+i,'kind':'inference.error','owner':'amateur','data':{
    'backend':'local','reason':'inference_error','transient':True,'retrying':True,'failures':i}})
  emit.assert_not_called()
  # Hitting the bounded retryable loop cap wakes diagnostics.
  agent.handle_runtime_event({'seq':40+threshold,'kind':'inference.error','owner':'amateur','data':{
   'backend':'local','reason':'inference_error','transient':True,'retrying':True,'failures':threshold}})
  assert emit.call_count == 1
  assert emit.call_args.args[1] == 'amateur'
  assert emit.call_args.args[4]['kind'] == 'inference.error'
  # A successful completion resets the retry loop counter for that owner.
  agent.handle_runtime_event({'seq':50,'kind':'request.complete','owner':'amateur','data':{'id':'r1'}})
  agent.handle_runtime_event({'seq':51,'kind':'inference.error','owner':'amateur','data':{
   'backend':'local','reason':'inference_error','transient':True,'retrying':True,'failures':1}})
  assert emit.call_count == 1
  # Any non-transient refusal alerts immediately on failure 1 regardless of wording.
  agent.handle_runtime_event({'seq':52,'kind':'inference.error','owner':'other','data':{
   'backend':'local','reason':'brand_new_provider_quirk','transient':False,'retrying':False,'failures':1}})
  assert emit.call_count == 2
  assert emit.call_args.args[1] == 'other'
  assert emit.call_args.args[4]['reason'] == 'brand_new_provider_quirk'
 assert agent._state['runtime_cursor'] == 52


def test_recovered_transient_burst_does_not_carry_into_the_next_attempt_sequence(tmp_path):
 # A single long turn can contain several unrelated transient bursts: a deploy
 # severed the stream, inference recovered, then an engine reload severed it
 # again. The worker restarts its own attempt counter at 1 for each sequence, so
 # the sidecar must not accumulate them into one stuck-loop alert.
 agent=sidecar(tmp_path)
 threshold=health.RETRYABLE_LOOP_ALERT_THRESHOLD
 with patch.object(agent,'emit') as emit:
  for i in range(1,threshold):
   agent.handle_runtime_event({'seq':60+i,'kind':'inference.error','owner':'long','data':{
    'backend':'local','reason':'inference_error','transient':True,'retrying':True,
    'attempt':i,'failures':i}})
  agent.handle_runtime_event({'seq':70,'kind':'inference.error','owner':'long','data':{
   'backend':'local','reason':'inference_error','transient':True,'retrying':True,
   'attempt':1,'failures':1}})
  emit.assert_not_called()
  # One continuous loop still reaches the cap and wakes diagnostics exactly once.
  for i in range(2,threshold+1):
   agent.handle_runtime_event({'seq':70+i,'kind':'inference.error','owner':'long','data':{
    'backend':'local','reason':'inference_error','transient':True,'retrying':True,
    'attempt':i,'failures':i}})
  emit.assert_called_once()
  assert emit.call_args.args[1]=='long'
 assert agent._state['runtime_cursor']==70+threshold


def test_deliberate_interruption_burst_never_wakes_diagnostics(tmp_path):
 agent=sidecar(tmp_path)
 # One session revert interrupts every queued delivery at the same instant;
 # that is retained work, not a retry loop against a failing backend.
 with patch.object(agent,'emit') as emit:
  for i in range(1, health.RETRYABLE_LOOP_ALERT_THRESHOLD * 3):
   agent.handle_runtime_event({'seq':300+i,'kind':'request.interrupted','owner':'child','data':{
    'reason':'interrupted','retrying':True,'attempts':i,
    'error':'Step interrupted (user): native recovery did not finish; retained work will retry'}})
  emit.assert_not_called()
 assert agent._state['runtime_cursor']==300+health.RETRYABLE_LOOP_ALERT_THRESHOLD*3-1
 # A non-deliberate interruption loop still reaches diagnostics at the cap.
 with patch.object(agent,'emit') as emit:
  for i in range(1, health.RETRYABLE_LOOP_ALERT_THRESHOLD+1):
   agent.handle_runtime_event({'seq':400+i,'kind':'request.interrupted','owner':'other','data':{
    'reason':'worker-exit','retrying':True,'attempts':i}})
  emit.assert_called_once()
  assert emit.call_args.args[4]['kind']=='request.interrupted'


def test_worker_restart_burst_never_wakes_diagnostics(tmp_path):
 agent=sidecar(tmp_path)
 # One worker or scheduler start marks every running delivery of an instance
 # interrupted at the same instant; that is retained work for the worker to
 # retry, not a retry loop against a failing backend.
 with patch.object(agent,'emit') as emit:
  for i in range(1, health.RETRYABLE_LOOP_ALERT_THRESHOLD*3):
   agent.handle_runtime_event({'seq':500+i,'kind':'request.interrupted','owner':'inst','data':{
    'id':f'delivery_{i}','reason':'worker-restart'}})
  emit.assert_not_called()
 assert agent._state['runtime_cursor']==500+health.RETRYABLE_LOOP_ALERT_THRESHOLD*3-1
 # Unexpected worker death still reaches diagnostics at the cap.
 with patch.object(agent,'emit') as emit:
  for i in range(1, health.RETRYABLE_LOOP_ALERT_THRESHOLD+1):
   agent.handle_runtime_event({'seq':600+i,'kind':'request.interrupted','owner':'other','data':{
    'reason':'worker-exit','retrying':True,'attempts':i}})
  emit.assert_called_once()
  assert emit.call_args.args[4]['kind']=='request.interrupted'


def test_backend_configuration_burst_never_wakes_diagnostics(tmp_path):
 agent=sidecar(tmp_path)
 # Applying a backend configuration edit stops the old runner and marks every
 # running delivery interrupted at once; the worker retries them on the new
 # backend. That is retained work rather than a retry loop against failure.
 with patch.object(agent,'emit') as emit:
  for i in range(1, health.RETRYABLE_LOOP_ALERT_THRESHOLD*3):
   agent.handle_runtime_event({'seq':700+i,'kind':'request.interrupted','owner':'inst','data':{
    'id':f'delivery_{i}','reason':'backend-configuration'}})
  emit.assert_not_called()
 assert agent._state['runtime_cursor']==700+health.RETRYABLE_LOOP_ALERT_THRESHOLD*3-1
 # A backend fault still alerts immediately through instance.configuration_error.
 with patch.object(agent,'emit') as emit:
  agent.handle_runtime_event({'seq':800,'kind':'instance.configuration_error','owner':'inst','data':{
   'error':'backend local requires a local provider'}})
  emit.assert_called_once()
  assert emit.call_args.args[4]['kind']=='instance.configuration_error'
 # Unexpected worker death still reaches diagnostics at the cap.
 with patch.object(agent,'emit') as emit:
  for i in range(1, health.RETRYABLE_LOOP_ALERT_THRESHOLD+1):
   agent.handle_runtime_event({'seq':900+i,'kind':'request.interrupted','owner':'other','data':{
    'reason':'worker-exit','retrying':True,'attempts':i}})
  emit.assert_called_once()
  assert emit.call_args.args[4]['kind']=='request.interrupted'


def test_retryable_interruption_burst_under_a_declared_restart_window_is_collateral(tmp_path):
 agent=sidecar(tmp_path)
 window={'targets':['inference','scheduler'],'reason':'deploy under test','expires_at':time.time()+60}
 details={'runtime_revision':13767947,'kind':'request.interrupted','reason':'request.interrupted',
          'backend':'local_cointelprofessional','attempts':1}
 summary='Native execution needs recovery (request.interrupted, request.interrupted)'
 # A scheduler stop leaves the worker retrying in place; those interruptions
 # resume after restore and must not wake diagnostics inside the declared window.
 with patch('cointos.health_guardian.read_window',return_value=window), \
      patch.object(agent,'_launch_neon') as launch, \
      patch.object(agent,'_mirror_to_cointos'):
  event=agent.emit('inference.failure','inst','critical',summary,details)
  assert event and event['maintenance']['reason']=='deploy under test'
  launch.assert_not_called()
 # The same burst without an approved window still reaches diagnostics.
 with patch('cointos.health_guardian.read_window',return_value=None), \
      patch.object(agent,'_launch_neon') as launch, \
      patch.object(agent,'_mirror_to_cointos'):
  assert agent.emit('inference.failure','inst','critical',summary,details) is not None
  launch.assert_called_once()
 # A different failure reason is not collateral just because the window is open.
 with patch('cointos.health_guardian.read_window',return_value=window), \
      patch.object(agent,'_launch_neon') as launch, \
      patch.object(agent,'_mirror_to_cointos'):
  terminal={'runtime_revision':13767948,'kind':'request.failed','reason':'worker-exit','attempts':3}
  assert agent.emit('inference.failure','inst','critical','Native execution needs recovery (request.failed, worker-exit)',terminal) is not None
  launch.assert_called_once()


def test_retryable_inference_error_under_an_inference_restart_window_is_collateral(tmp_path):
 agent=sidecar(tmp_path)
 window={'targets':['inference'],'reason':'engine cutover under test','expires_at':time.time()+60}
 # The worker's own inference.error loop is what a stopped engine produces: the
 # scheduler's engine call fails while the unit restarts. A declared window on
 # inference explains exactly that retryable collateral.
 details={'runtime_revision':14254636,'kind':'inference.error','reason':'inference_error',
          'transient':True,'retrying':True,'backend':'local','failures':5}
 summary='Native execution needs recovery (inference.error, inference_error)'
 with patch('cointos.health_guardian.read_window',return_value=window), \
      patch.object(agent,'_launch_neon') as launch, \
      patch.object(agent,'_mirror_to_cointos'):
  event=agent.emit('inference.failure','inst','critical',summary,details)
  assert event and event['maintenance']['reason']=='engine cutover under test'
  launch.assert_not_called()
 # Without a window the identical loop is a real failure and wakes diagnostics.
 with patch('cointos.health_guardian.read_window',return_value=None), \
      patch.object(agent,'_launch_neon') as launch, \
      patch.object(agent,'_mirror_to_cointos'):
  assert agent.emit('inference.failure','inst','critical',summary,details) is not None
  launch.assert_called_once()
 # A window that does not cover inference leaves an engine restart unexplained.
 other={'targets':['cointos'],'reason':'control plane only','expires_at':time.time()+60}
 with patch('cointos.health_guardian.read_window',return_value=other), \
      patch.object(agent,'_launch_neon') as launch, \
      patch.object(agent,'_mirror_to_cointos'):
  assert agent.emit('inference.failure','inst','critical',summary,details) is not None
  launch.assert_called_once()


def test_retryable_inference_error_during_engine_cold_start_is_held_until_warmup_ends(tmp_path):
 agent=sidecar(tmp_path)
 threshold=health.RETRYABLE_LOOP_ALERT_THRESHOLD
 base={'backend':'local','reason':'inference_error','transient':True,'retrying':True}
 with patch.object(health,'inference_engine_cold_starting',return_value=True), \
      patch.object(agent,'emit') as emit:
  for i in range(1,threshold+1):
   agent.handle_runtime_event({'seq':900+i,'kind':'inference.error','owner':'boot','data':{**base,'failures':i}})
  emit.assert_not_called()
  assert agent._state['runtime_cursor']==900+threshold
 # Once the engine answers or the bounded grace expires, the same loop alerts.
 with patch.object(health,'inference_engine_cold_starting',return_value=False), \
      patch.object(agent,'emit') as emit:
  agent.handle_runtime_event({'seq':906,'kind':'inference.error','owner':'boot','data':{**base,'failures':6}})
  emit.assert_called_once()
  assert emit.call_args.args[1]=='boot'
 # A non-transient error still wakes diagnostics immediately during cold start.
 with patch.object(health,'inference_engine_cold_starting',return_value=True), \
      patch.object(agent,'emit') as emit:
  agent.handle_runtime_event({'seq':907,'kind':'inference.error','owner':'bad','data':{
   'backend':'local','reason':'inference_error','transient':False,'retrying':False,'failures':1}})
  emit.assert_called_once()


def test_inference_engine_cold_starting_checks_recent_processes_and_failing_health(tmp_path):
 proc_root=tmp_path/'proc'; proc_root.mkdir()
 (proc_root/'stat').write_text('cpu 0 0 0 0\nbtime 1000000\n',encoding='utf-8')
 def add_proc(pid, comm, cmdline, start_ticks):
  pdir=proc_root/str(pid); pdir.mkdir()
  (pdir/'comm').write_text(comm+'\n',encoding='utf-8')
  (pdir/'cmdline').write_bytes(cmdline)
  fields=['S']+['0']*18+[str(start_ticks),'0']
  (pdir/'stat').write_text(f"{pid} ({comm}) {' '.join(fields)}\n",encoding='utf-8')
 def set_start(pid,comm,start_ticks):
  (proc_root/str(pid)/'stat').write_text(f"{pid} ({comm}) {' '.join(['S']+['0']*18+[str(start_ticks),'0'])}\n",encoding='utf-8')
 add_proc(10,'python',b'/usr/bin/python\x00-m\x00cointos_scheduler.engine\x00--config\x00x\x00',35000)
 add_proc(11,'flash_serve',b'/usr/local/bin/flash_serve\x00--port\x008730\x00',35200)
 # A shell command mentioning the module is not the supervisor process.
 add_proc(12,'bash',b'/bin/bash\x00-c\x00python -m cointos_scheduler.engine\x00',90000)
 probe=('halogen','http://127.0.0.1:8731/health',('flash_serve',),True)
 now=1000400.0
 with patch.object(health,'resolve_local_inference_probe',return_value=probe), \
      patch.object(health.os,'sysconf',return_value=100):
  with patch.object(health,'probe_http',return_value=(False,'reset')) as http:
   assert _real_inference_engine_cold_starting(now=now,proc_root=proc_root) is True
   http.assert_called_once()
  with patch.object(health,'probe_http',return_value=(True,'ok')):
   assert _real_inference_engine_cold_starting(now=now,proc_root=proc_root) is False
  with patch.object(health,'probe_http',return_value=(False,'reset')):
   # Beyond the bounded grace the same processes are not a fresh cold start.
   assert _real_inference_engine_cold_starting(now=now+200.0,proc_root=proc_root) is False
 # An old supervisor or old engine process is never treated as a cold start.
 set_start(10,'python',5000)
 with patch.object(health,'resolve_local_inference_probe',return_value=probe), \
      patch.object(health.os,'sysconf',return_value=100), \
      patch.object(health,'probe_http') as http:
  assert _real_inference_engine_cold_starting(now=now,proc_root=proc_root) is False
  http.assert_not_called()
 set_start(10,'python',35000)
 set_start(11,'flash_serve',5000)
 with patch.object(health,'resolve_local_inference_probe',return_value=probe), \
      patch.object(health.os,'sysconf',return_value=100), \
      patch.object(health,'probe_http') as http:
  assert _real_inference_engine_cold_starting(now=now,proc_root=proc_root) is False
  http.assert_not_called()


def test_all_runtime_error_kinds_and_lifecycle_mirror_reach_diagnostics(tmp_path):
 from cointos_scheduler import lifecycle_push
 assert health.LIFECYCLE_KINDS == lifecycle_push.LIFECYCLE_KINDS
 assert health.RUNTIME_ERROR_KINDS <= health.LIFECYCLE_KINDS
 agent=sidecar(tmp_path)
 seq=100
 with patch.object(agent,'emit') as emit:
  # Non-retryable error kinds wake diagnostics on first occurrence, even with novel reason wording.
  for kind in sorted(health.RUNTIME_ERROR_KINDS - health.RETRYABLE_LOOP_KINDS):
   seq += 1
   agent.handle_runtime_event({'seq':seq,'kind':kind,'owner':f'inst-{kind}','data':{'reason':'novel_unlisted_reason'}})
  assert emit.call_count == len(health.RUNTIME_ERROR_KINDS - health.RETRYABLE_LOOP_KINDS)
  # Retryable loop kinds (request.interrupted, daemon.failed, credential.retry) wake at the bounded loop cap.
  for kind in ('request.interrupted', 'daemon.failed', 'credential.retry'):
   before = emit.call_count
   for attempt in range(1, health.RETRYABLE_LOOP_ALERT_THRESHOLD):
    seq += 1
    agent.handle_runtime_event({'seq':seq,'kind':kind,'owner':f'loop-{kind}','data':{'retrying':True,'attempts':attempt}})
   assert emit.call_count == before
   seq += 1
   agent.handle_runtime_event({'seq':seq,'kind':kind,'owner':f'loop-{kind}','data':{'retrying':True,'attempts':health.RETRYABLE_LOOP_ALERT_THRESHOLD}})
   assert emit.call_count == before + 1
   assert emit.call_args.args[4]['kind'] == kind
