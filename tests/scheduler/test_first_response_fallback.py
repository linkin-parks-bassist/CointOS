"""First-response errors can try router alternatives without replaying useful work."""
from unittest.mock import patch
import pytest
from cointos_scheduler import native_events, service, store, worker
from tests.scheduler.test_worker_recovery import _setup_instance, _add_request


def setup(tmp_path, **extra):
    root,instance=_setup_instance(tmp_path/'state','child',lifetime='job')
    config={'backends':{
        'local':{'location':'hosted','mode':'opencode','provider':'openai','model':'bad'},
        'other-openai':{'location':'hosted','mode':'opencode','provider':'openai','model':'other'},
        'good':{'location':'hosted','mode':'opencode','provider':'opencode-go','model':'good'},
    }}
    instance.update(backend_fallbacks=['other-openai','good'],**extra)
    with store.transaction(root) as db:store.put(db,'instances','child',instance)
    request=_add_request(root,'child','input','Original task',state='failed')
    return root,instance,request,config


def test_auth_refusal_skips_same_provider_keeps_job_and_input(tmp_path):
    root,old,request,config=setup(tmp_path)
    assert service.first_response_fallback(root,'child',config,'input','This ChatGPT sign-in has expired or was revoked')
    with store.connect(root) as db:
        current=store.require(db,'instances','child');pending=store.require(db,'requests','input')
        assert current['id']==old['id'] and current['backend']=='good'
        assert current['session']==old['session']
        assert pending['text']=='Original task' and pending['state']=='interrupted'
        assert not service.first_response_fallback(root,'child',config,'input','authentication refused')


def test_fallback_preserves_native_auth_failure_after_generic_wait_error(tmp_path):
    root, instance, _, config = setup(tmp_path)
    with store.transaction(root) as db:
        native_events.failure(db, instance, {
            'name': 'provider.auth',
            'message': 'Your sign-in has expired or was revoked.',
        }, request='input')

    assert service.first_response_fallback(root, 'child', config, 'input', 'native execution wait failed')

    with store.connect(root) as db:
        fallback, = store.events(db, 'child', kind='backend.fallback')
        assert fallback['data']['reason'] == 'access_refused'
        assert store.require(db, 'backend_health', 'local')['reason'] == 'access_refused'
        assert {event['data']['reason'] for event in store.events(db, 'child', kind='inference.failed')} == {
            'access_refused',
        }


def test_deliberate_abort_does_not_fall_back(tmp_path):
    root, old, _, config = setup(tmp_path)
    assert not service.first_response_fallback(root, 'child', config, 'input', 'Step interrupted')
    with store.connect(root) as db:
        assert store.require(db, 'instances', 'child')['backend'] == old['backend']
        assert not store.events(db, 'child', kind='backend.fallback')


@pytest.mark.parametrize('state',['paused','stopped','deleted','complete'])
def test_holds_and_completed_jobs_never_fall_back(tmp_path,state):
    root,_,_,config=setup(tmp_path,state=state)
    assert not service.first_response_fallback(root,'child',config,'input','authentication refused')


def test_queued_private_input_limits_fallback(tmp_path):
    root,_,_,config=setup(tmp_path)
    _add_request(root,'child','private','Private followup')
    with store.transaction(root) as db:
        r=store.require(db,'requests','private');r['allowed_providers']=['openai'];store.put(db,'requests','private',r)
    assert not service.first_response_fallback(root,'child',config,'input','authentication refused')


@pytest.mark.parametrize('output',[
    {'type':'assistant','error':{'message':'failed'},'text':'Some output'},
    {'type':'assistant','error':{'message':'failed'},'content':[{'type':'text','text':'Some output'}]},
    {'type':'assistant','error':{'message':'failed'},'content':[{'type':'tool-call','id':'effect'}]},
    {'type':'tool','content':'effect completed'},
])
def test_no_fallback_after_any_useful_output_or_tool(output):
    messages=[{'type':'user','id':worker.request_message_id('input')},output]
    assert not worker.unusable_first_response(messages,{'id':'input'})


def test_verified_first_error_is_eligible():
    messages=[{'type':'user','id':worker.request_message_id('input')},
              {'type':'assistant','finish':'error','error':{'message':'refused'},'content':[]}]
    assert worker.unusable_first_response(messages,{'id':'input'})


def test_admission_fences_provider_and_backend_but_preserves_replay(tmp_path):
    root,_,_,config=setup(tmp_path)
    svc={'root':root,'config':config,'input_notices':set()}
    with patch.object(service,'ensure_worker'):
        with pytest.raises(ValueError,match='provider is not permitted'):
            service.submit_input(svc,'child',{'id':'private','text':'private','allowed_providers':['github-copilot']})
        body={'id':'followup','text':'followup','expected_backend':'local','allowed_providers':['openai']}
        original=service.submit_input(svc,'child',body)
        with store.transaction(root) as db:
            current=store.require(db,'instances','child');current['backend']='good';store.put(db,'instances','child',current)
        assert service.submit_input(svc,'child',body)==original
        with pytest.raises(ValueError,match='backend changed'):
            service.submit_input(svc,'child',{**body,'id':'new'})


def test_native_metadata_does_not_hide_first_error():
    request={'id':'input'}
    messages=[{'type':'model-switched'},{'type':'idle'}, {'type':'user','id':worker.request_message_id('input')},
              {'type':'assistant','error':{'message':'refused'},'content':[]}]
    assert worker.unusable_first_response(messages,request)
    messages.append({'type':'tool','content':'effect'})
    assert not worker.unusable_first_response(messages,request)
