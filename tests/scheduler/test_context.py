import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, web
from cointos_scheduler import context, service, store
from cointos_scheduler.context import project
from tests.scheduler.test_runtime import start


class Projection(unittest.TestCase):
    def test_replaces_prior_native_turns_preserves_current_tools_and_prefix(self):
        request={'text':'current-event','context':{'version':1,'instructions':'identity',
            'history':[{'role':'user','content':'older event'}],'wake':'handle current'}}
        tool={'role':'tool','tool_call_id':'effect','content':'effect already completed'}
        body={'messages':[{'role':'system','content':'native harness'},
            {'role':'user','content':'discarded native history'}, {'role':'assistant','content':'old work'},
            {'role':'user','content':'current-event'},
            {'role':'assistant','tool_calls':[{'id':'effect'}]},tool]}
        result=project(body,request)
        self.assertNotIn('discarded native history',str(result))
        self.assertEqual(result['messages'][-1],tool)
        self.assertEqual(result['runtime_prefix_messages'],3)
        self.assertEqual(result['messages'][result['runtime_prefix_messages']]['content'],'current-event')
        self.assertEqual([v['content'] for v in result['messages'][:4]],['native harness','identity','older event','current-event'])
        with self.assertRaises(ValueError):project({**body,'messages':body['messages'][:3]},request)
        with self.assertRaises(ValueError):project({**body,'messages':body['messages']+[body['messages'][3]]},request)

    def test_preserve_native_history_retains_prior_task_assistant_and_tool_trace(self):
        prior_call={'role':'assistant','tool_calls':[{'id':'prior_tool','function':{'name':'record','arguments':'{"code":"ALPHA-7"}'}}]}
        prior_tool={'role':'tool','tool_call_id':'prior_tool','content':'stored ALPHA-7'}
        prior_answer={'role':'assistant','content':'Recorded ALPHA-7 and waiting for follow-up.'}
        active_call={'role':'assistant','tool_calls':[{'id':'active_tool','function':{'name':'verify','arguments':'{}'}}]}
        active_tool={'role':'tool','tool_call_id':'active_tool','content':'verified ALPHA-7'}
        request={'text':'follow-up event','context':{'version':1,'instructions':'ephemeral job',
            'history':[{'role':'user','content':'inherited parent event'},{'role':'user','content':'initial task'}],
            'wake':'','preserve_native_history':True}}
        step1_body={'messages':[
            {'role':'system','content':'native harness'},
            {'role':'user','content':'initial task'},
            prior_call, prior_tool, prior_answer,
            {'role':'user','content':'follow-up event'},
        ]}
        step2_body={'messages':step1_body['messages']+[active_call, active_tool]}
        r1=project(step1_body,request)
        r2=project(step2_body,request)
        expected_prefix=[
            {'role':'system','content':'native harness'},
            {'role':'system','content':'ephemeral job'},
            {'role':'user','content':'inherited parent event'},
            {'role':'user','content':'initial task'},
            prior_call, prior_tool, prior_answer,
        ]
        self.assertEqual(r1['runtime_prefix_messages'],len(expected_prefix))
        self.assertEqual(r2['runtime_prefix_messages'],len(expected_prefix))
        self.assertEqual(r1['messages'][:r1['runtime_prefix_messages']],expected_prefix)
        self.assertEqual(r2['messages'][:r2['runtime_prefix_messages']],expected_prefix)
        self.assertEqual(r1['messages'][r1['runtime_prefix_messages']],{'role':'user','content':'follow-up event'})
        self.assertEqual(r2['messages'][r2['runtime_prefix_messages']],{'role':'user','content':'follow-up event'})
        self.assertEqual(sum(1 for m in r2['messages'] if m.get('role')=='user' and m.get('content')=='follow-up event'),1)
        self.assertEqual(sum(1 for m in r2['messages'] if m.get('role')=='user' and m.get('content')=='initial task'),1)
        self.assertEqual(r2['messages'][-2:],[active_call, active_tool])

    def test_preserve_native_history_validation_and_edge_cases(self):
        for bad in (1, 'true', None, []):
            with self.assertRaises(ValueError):
                context.validate({'version':1,'instructions':'','history':[],'wake':'','preserve_native_history':bad})
        request={'text':'continue','context':{'version':1,'instructions':'job','history':[],'wake':'','preserve_native_history':True}}
        # Repeated user text across turns selects the latest turn boundary without discarding earlier turns.
        body={'messages':[
            {'role':'system','content':'harness'},
            {'role':'user','content':[{'type':'text','text':'multipart prior'}]},
            {'role':'user','content':'continue'},
            {'role':'assistant','content':'first continuation'},
            {'role':'user','content':'continue'},
        ]}
        result=project(body,request)
        self.assertEqual(result['runtime_prefix_messages'],5)
        self.assertEqual(result['messages'][5],{'role':'user','content':'continue'})
        self.assertEqual(result['messages'][4],{'role':'assistant','content':'first continuation'})
        recovered = project({'messages':[{'role':'system','content':'harness'},
            {'role':'user','content':'other'}]},request)
        self.assertEqual(recovered['runtime_context_anchor_fallback'],
                         'missing-anchor-native-history-retained')
        self.assertEqual(recovered['messages'][-1]['content'], 'other')

    def test_recovery_without_ephemeral_anchor_retains_completed_effect_and_summary(self):
        tool = {'role':'tool','tool_call_id':'done','content':'EFFECT_ALREADY_COMPLETED'}
        body = {'messages':[{'role':'system','content':'harness'},
            {'role':'assistant','content':'NATIVE_WORKING_SUMMARY'},
            {'role':'assistant','tool_calls':[{'id':'done'}]}, tool,
            {'role':'user','content':'Continue the interrupted turn.'}]}
        request = {'text':'Original admitted event removed during recovery', 'context':{
            'version':1,'instructions':'Frozen job instructions',
            'history':[{'role':'user','content':'DO_NOT_REIMPORT_ARCHIVED_EVENT'}],
            'wake':'DO_NOT_REPLAY_WAKE','preserve_native_history':True}}
        result = project(body, request)
        self.assertEqual(result['messages'][2:], body['messages'][1:])
        self.assertIn(tool, result['messages'])
        self.assertNotIn('DO_NOT_REIMPORT', str(result))
        self.assertNotIn('DO_NOT_REPLAY_WAKE', str(result))
        # A persisted offset plus ambiguous anchors must also avoid recursion.
        ambiguous = {**body, 'messages':body['messages'] + [
            {'role':'user','content':request['text']}, {'role':'user','content':request['text']}]}
        cold = {**request, 'context':{**request['context'],'preserve_native_history':False}}
        result = project(ambiguous, cold, native_anchor_offset=-999)
        self.assertIn(tool, result['messages'])
        self.assertEqual(result['runtime_context_anchor_fallback'],
                         'missing-anchor-native-history-retained')

    def test_provider_metadata_is_explicit_and_cannot_replace_execution_fields(self):
        from cointos_scheduler import model
        base={'mode':'request','location':'local','model':'fixture','url':'http://localhost/v1'}
        model.validate({**base,'body_defaults':{'assistant':'identity'},'message_prefix_field':'cache_prefix_messages'})
        with self.assertRaises(ValueError):model.validate({**base,'body_defaults':{'messages':[]}})
        with self.assertRaises(ValueError):model.validate({**base,'message_prefix_field':'model'})


class PreservedNativeHistoryGateway(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.received = []

        async def upstream(request):
            self.received.append(await request.json())
            return web.Response(
                body=b'data: {"choices":[{"delta":{"content":"ok"}}]}' + b'\n\ndata: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        self.provider_runner, provider_url = await start(provider)
        self.addAsyncCleanup(self.provider_runner.cleanup)

        self.config = {'backends': {'hosted': {
            'mode': 'request', 'location': 'hosted', 'model': 'fixture',
            'url': provider_url + '/v1', 'message_prefix_field': 'cache_prefix_messages',
        }}}
        self.patch = patch.object(service, 'ensure_worker')
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.app = service.application(self.root / 'state', self.config, 'http://placeholder')
        self.runner, self.url = await start(self.app)
        self.addAsyncCleanup(self.runner.cleanup)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)

    def _activate(self, instance_id, request_id):
        with store.transaction(self.app['service']['root']) as db:
            inst = store.require(db, 'instances', instance_id)
            inst['active_request'] = request_id
            inst['state'] = 'running'
            store.put(db, 'instances', instance_id, inst)

    async def _infer(self, instance_id, body):
        headers = {'Authorization': 'Bearer ' + service.instance_token(self.app['service'], instance_id)}
        async with self.http.post(self.url + '/v1/chat/completions', json=body, headers=headers) as response:
            text = await response.text()
            self.assertEqual(response.status, 200, text)
            return text

    async def test_direct_native_ui_input_keeps_episode_when_no_scheduler_input_is_active(self):
        ident = 'direct-ui'
        service.create(self.app['service'], {'id':ident,'backend':'hosted',
            'station':{'directory':str(self.work),'tools':[]}})
        anchor={'id':'anchor','instance':ident,'text':'episode anchor','state':'complete',
                'context':{'version':1,'instructions':'Current identity','history':[],
                           'wake':'','continuation_seconds':900}}
        with store.transaction(self.app['service']['root']) as db:
            store.put(db,'requests','anchor',anchor)
            store.put(db,'context_episodes',ident,{'request':'anchor','native_offset':2})
        await self._infer(ident,{'stream':True,'messages':[
            {'role':'system','content':'Native system'},
            {'role':'user','content':'ANCIENT-USER'},
            {'role':'assistant','content':'ANCIENT-ASSISTANT'},
            {'role':'user','content':'episode anchor'},
            {'role':'assistant','content':'Retained current work'},
            {'role':'user','content':'Direct typed follow-up'}]})
        delivered=self.received[-1]['messages']
        self.assertNotIn('ANCIENT-',str(delivered))
        self.assertIn('Retained current work',str(delivered))
        self.assertEqual(delivered[-1]['content'],'Direct typed follow-up')

    async def test_scheduler_input_without_context_packet_keeps_episode_projection(self):
        ident = 'notice-input'
        service.create(self.app['service'], {'id': ident, 'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': []}})
        anchor = {'id': 'anchor', 'instance': ident, 'text': 'episode anchor', 'state': 'complete',
                  'context': {'version': 1, 'instructions': 'Current identity', 'history': [],
                              'wake': '', 'continuation_seconds': 900}}
        notice = {'id': 'ctxrefresh_generated', 'instance': ident,
                  'text': 'You’re close to the hard context limit. Save and refresh.', 'state': 'running'}
        with store.transaction(self.app['service']['root']) as db:
            store.put(db, 'requests', 'anchor', anchor)
            store.put(db, 'requests', 'ctxrefresh_generated', notice)
            store.put(db, 'context_episodes', ident, {'request': 'anchor', 'native_offset': 2})
        self._activate(ident, 'ctxrefresh_generated')
        await self._infer(ident, {'stream': True, 'messages': [
            {'role': 'system', 'content': 'Native system'},
            {'role': 'user', 'content': 'ANCIENT-USER'},
            {'role': 'assistant', 'content': 'ANCIENT-ASSISTANT'},
            {'role': 'user', 'content': 'episode anchor'},
            {'role': 'assistant', 'content': 'Retained current work'},
            {'role': 'user', 'content': notice['text']}]})
        delivered = self.received[-1]['messages']
        self.assertNotIn('ANCIENT-', str(delivered))
        self.assertIn('Retained current work', str(delivered))
        self.assertEqual(delivered[-1]['content'], notice['text'])

    async def test_revived_ephemeral_followup_sends_prior_assistant_and_tool_trace_to_provider(self):
        # 1. Original job records a distinctive assistant + completed tool trace, then completes.
        service.create(self.app['service'], {
            'id': 'job-1', 'lifetime': 'job', 'completion': 'explicit', 'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': []},
        })
        init_ctx = {'version': 1, 'instructions': 'Ephemeral job instructions.', 'history': [], 'wake': '', 'preserve_native_history': True}
        service.submit_input(self.app['service'], 'job-1', {'id': 'req-1', 'text': 'Initial task: inspect artifact.', 'context': init_ctx})
        self._activate('job-1', 'req-1')

        first_tool_call = {'role': 'assistant', 'tool_calls': [{'id': 'tc_inspect', 'type': 'function', 'function': {'name': 'inspect', 'arguments': '{}'}}]}
        first_tool_result = {'role': 'tool', 'tool_call_id': 'tc_inspect', 'content': 'artifact checksum=REVIVE-CHECKSUM-942'}
        first_assistant = {'role': 'assistant', 'content': 'Recorded distinctive detail REVIVE-DETAIL-8841 from artifact.'}
        native_turn1 = [
            {'role': 'system', 'content': 'native harness'},
            {'role': 'user', 'content': 'Initial task: inspect artifact.'},
            first_tool_call,
            first_tool_result,
        ]
        await self._infer('job-1', {'messages': native_turn1, 'stream': True})
        with store.transaction(self.app['service']['root']) as db:
            inst = store.require(db, 'instances', 'job-1')
            inst['state'] = 'complete'
            store.put(db, 'instances', 'job-1', inst)

        # 2. Revived incarnation imports the prior transcript and receives a follow-up event.
        service.create(self.app['service'], {
            'id': 'job-2', 'lifetime': 'job', 'completion': 'explicit', 'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': []},
            'history': {'format': 'opencode.projected.v1', 'data': {'info': {'id': 'sess'}, 'messages': ['imported']}},
        })
        followup_text = 'Event ev2 | follow-up: quote the checksum and detail you found.'
        followup_ctx = {'version': 1, 'instructions': 'Ephemeral job instructions.', 'history': [], 'wake': '', 'preserve_native_history': True}
        service.submit_input(self.app['service'], 'job-2', {'id': 'req-2', 'text': followup_text, 'context': followup_ctx})
        self._activate('job-2', 'req-2')

        # 3. Provider call on follow-up step 1 (before follow-up tool) and step 2 (after follow-up tool).
        revived_step1 = native_turn1 + [first_assistant, {'role': 'user', 'content': followup_text}]
        await self._infer('job-2', {'messages': revived_step1, 'stream': True})
        sent1 = self.received[-1]
        msgs1 = sent1['messages']
        self.assertEqual([m['content'] for m in msgs1[:3]], ['native harness', 'Ephemeral job instructions.', 'Initial task: inspect artifact.'])
        self.assertIn(first_tool_call, msgs1)
        self.assertIn(first_tool_result, msgs1)
        self.assertIn(first_assistant, msgs1)
        self.assertIn('REVIVE-CHECKSUM-942', json.dumps(msgs1))
        self.assertIn('REVIVE-DETAIL-8841', json.dumps(msgs1))
        self.assertEqual(sum(1 for m in msgs1 if m.get('role') == 'user' and m.get('content') == followup_text), 1)
        prefix1 = sent1['cache_prefix_messages']
        self.assertEqual(msgs1[prefix1], {'role': 'user', 'content': followup_text})

        followup_tool_call = {'role': 'assistant', 'tool_calls': [{'id': 'tc_complete', 'type': 'function', 'function': {'name': 'complete_job', 'arguments': '{}'}}]}
        followup_tool_result = {'role': 'tool', 'tool_call_id': 'tc_complete', 'content': 'completed'}
        await self._infer('job-2', {'messages': revived_step1 + [followup_tool_call, followup_tool_result], 'stream': True})
        sent2 = self.received[-1]
        self.assertEqual(sent2['cache_prefix_messages'], prefix1)
        self.assertEqual(sent2['messages'][:prefix1], msgs1[:prefix1])
        self.assertEqual(sent2['messages'][-2:], [followup_tool_call, followup_tool_result])
        self.assertEqual(sum(1 for m in sent2['messages'] if m.get('role') == 'user' and m.get('content') == followup_text), 1)

    async def test_dormant_live_ephemeral_wait_wake_sends_prior_working_context_to_provider(self):
        service.create(self.app['service'], {
            'id': 'child-live', 'lifetime': 'job', 'completion': 'explicit', 'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': []},
        })
        ctx = {'version': 1, 'instructions': 'Live ephemeral instructions.', 'history': [], 'wake': '', 'preserve_native_history': True}
        service.submit_input(self.app['service'], 'child-live', {'id': 'req-init', 'text': 'Initial job: compute token then wait.', 'context': ctx})
        self._activate('child-live', 'req-init')

        wait_call = {'role': 'assistant', 'tool_calls': [{'id': 'tc_wait', 'type': 'function', 'function': {'name': 'wait_for_events', 'arguments': '{}'}}]}
        wait_result = {'role': 'tool', 'tool_call_id': 'tc_wait', 'content': 'status=waiting token=DORMANT-TOKEN-5519'}
        wait_reply = {'role': 'assistant', 'content': 'Paused with DORMANT-DETAIL-5519 until parent replies.'}
        turn1 = [
            {'role': 'system', 'content': 'native harness'},
            {'role': 'user', 'content': 'Initial job: compute token then wait.'},
            wait_call, wait_result,
        ]
        await self._infer('child-live', {'messages': turn1, 'stream': True})

        # Child enters dormant waiting state, then wakes on follow-up delivery on the SAME live instance.
        with store.transaction(self.app['service']['root']) as db:
            inst = store.require(db, 'instances', 'child-live')
            inst['state'] = 'idle'
            inst['awaiting_event'] = True
            inst.pop('active_request', None)
            store.put(db, 'instances', 'child-live', inst)

        wake_text = 'Event ev_wake | parent reply: resume with the saved token.'
        service.submit_input(self.app['service'], 'child-live', {'id': 'req-wake', 'text': wake_text, 'context': ctx})
        self._activate('child-live', 'req-wake')
        await self._infer('child-live', {'messages': turn1 + [wait_reply, {'role': 'user', 'content': wake_text}], 'stream': True})

        sent = self.received[-1]
        msgs = sent['messages']
        self.assertIn('Initial job: compute token then wait.', json.dumps(msgs))
        self.assertIn('DORMANT-TOKEN-5519', json.dumps(msgs))
        self.assertIn('DORMANT-DETAIL-5519', json.dumps(msgs))
        self.assertIn(wait_call, msgs)
        self.assertIn(wait_result, msgs)
        self.assertIn(wait_reply, msgs)
        self.assertEqual(sum(1 for m in msgs if m.get('role') == 'user' and m.get('content') == wake_text), 1)
        self.assertEqual(msgs[sent['cache_prefix_messages']], {'role': 'user', 'content': wake_text})

    async def test_persistent_identity_default_still_discards_prior_native_turns(self):
        service.create(self.app['service'], {
            'id': 'persistent-1', 'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': []},
        })
        ctx = {'version': 1, 'instructions': 'Persistent persona.', 'history': [{'role': 'user', 'content': 'rotated event 1'}], 'wake': ''}
        service.submit_input(self.app['service'], 'persistent-1', {'id': 'req-p', 'text': 'current persistent event', 'context': ctx})
        self._activate('persistent-1', 'req-p')
        await self._infer('persistent-1', {'messages': [
            {'role': 'system', 'content': 'native harness'},
            {'role': 'user', 'content': 'old native turn'},
            {'role': 'assistant', 'content': 'SHOULD-BE-DISCARDED'},
            {'role': 'user', 'content': 'current persistent event'},
        ], 'stream': True})
        sent = self.received[-1]
        self.assertNotIn('SHOULD-BE-DISCARDED', json.dumps(sent['messages']))
        self.assertEqual([m['content'] for m in sent['messages']], [
            'native harness', 'Persistent persona.', 'rotated event 1', 'current persistent event',
        ])
        self.assertEqual(sent['cache_prefix_messages'], 3)

    async def test_compaction_summary_remains_authoritative_with_preserve_native_history(self):
        service.create(self.app['service'], {
            'id': 'job-compact', 'lifetime': 'job', 'completion': 'explicit', 'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': []},
        })
        ctx = {'version': 1, 'instructions': 'Ephemeral instructions.', 'history': [{'role': 'user', 'content': 'old inherited event'}], 'wake': '', 'preserve_native_history': True}
        service.submit_input(self.app['service'], 'job-compact', {'id': 'req-c1', 'text': 'long task', 'context': ctx})
        self._activate('job-compact', 'req-c1')

        # Compaction call marks this request compacted in durable store.
        await self._infer('job-compact', {'runtime_purpose': 'compaction', 'messages': [
            {'role': 'system', 'content': 'Summarize transcript.'},
            {'role': 'user', 'content': 'long task'},
            {'role': 'assistant', 'content': 'lots of work'},
        ], 'stream': True})
        # Subsequent call in same request uses after_compaction: summary is authoritative, old history not re-injected.
        self.assertEqual(self.received[-1]['user'], 'job-compact:client:compaction')
        post_tool = {'role': 'tool', 'tool_call_id': 'tc_after', 'content': 'post-compaction effect'}
        await self._infer('job-compact', {'messages': [
            {'role': 'system', 'content': 'native harness'},
            {'role': 'user', 'content': 'AUTHORITATIVE COMPACTION SUMMARY'},
            {'role': 'assistant', 'tool_calls': [{'id': 'tc_after'}]},
            post_tool,
        ], 'stream': True})
        sent_after = self.received[-1]
        self.assertIn('AUTHORITATIVE COMPACTION SUMMARY', json.dumps(sent_after['messages']))
        self.assertNotIn('old inherited event', json.dumps(sent_after['messages']))
        self.assertEqual(sent_after['messages'][-1], post_tool)

        # Follow-up request after compaction preserves the compaction summary and post-compaction trace.
        next_ctx = {'version': 1, 'instructions': 'Ephemeral instructions.', 'history': [], 'wake': '', 'preserve_native_history': True}
        service.submit_input(self.app['service'], 'job-compact', {'id': 'req-c2', 'text': 'follow-up after compaction', 'context': next_ctx})
        self._activate('job-compact', 'req-c2')
        await self._infer('job-compact', {'messages': [
            {'role': 'system', 'content': 'native harness'},
            {'role': 'user', 'content': 'AUTHORITATIVE COMPACTION SUMMARY'},
            {'role': 'assistant', 'tool_calls': [{'id': 'tc_after'}]},
            post_tool,
            {'role': 'assistant', 'content': 'Done after compaction.'},
            {'role': 'user', 'content': 'follow-up after compaction'},
        ], 'stream': True})
        sent_next = self.received[-1]
        self.assertIn('AUTHORITATIVE COMPACTION SUMMARY', json.dumps(sent_next['messages']))
        self.assertIn(post_tool, sent_next['messages'])
        self.assertEqual(sent_next['messages'][sent_next['cache_prefix_messages']], {'role': 'user', 'content': 'follow-up after compaction'})
