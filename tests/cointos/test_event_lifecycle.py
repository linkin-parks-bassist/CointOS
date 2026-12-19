import contextlib
import json
import unittest

import pytest
from cointos import service, storage
import tests.cointos.test_events as fixtures

pytestmark = pytest.mark.usefixtures('event_connections')


class Lifecycle(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.Events.asyncSetUp
    post=fixtures.Events.post
    get=fixtures.Events.get
    actor_headers=fixtures.Events.actor_headers

    async def exhausted(self, identity='librarian', execution=None, seq=1):
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            record=storage.require(db,'identities',identity)
        execution=execution or record['instance']
        self.instances[execution].update(state='exhausted',exhausted=True)
        self.runtime_events.append({'seq':seq,'owner':execution,'kind':'context.exhausted','at':1,
            'data':{'session':'generated-session','request':'generated-request','transcript_available':True}})
        return execution

    async def test_messages_and_file_events_use_identical_input_route(self):
        await self.post('/subscriptions',{'id':'file-watch','stream':'files','target':'librarian'})
        await self.post('/events',{'stream':'files','type':'changed','payload':{'text':'file event'}})
        await self.post('/tools/send_message',{'to':'librarian','text':'addressed event'},self.actor_headers('planner'))
        await self.post('/tick',{})
        deliveries=[(p,b) for method,p,b in self.runtime_calls if method=='POST' and len(p)==3]
        self.assertEqual([p[2] for p,b in deliveries],['inputs','inputs'])
        self.assertEqual([b['mode'] for p,b in deliveries],['inject','inject'])
        self.assertFalse(any(p[-1] in ('messages','wake') for p,b in deliveries))

    async def test_stream_override_applies_to_addressed_events_too(self):
        config=self.app['service']['root']/'identities/librarian/agent.json'
        value=json.loads(config.read_text());value['stream_event_delivery']={'agent.messages':'queue'};config.write_text(json.dumps(value))
        await self.post('/tools/send_message',{'to':'librarian','text':'queued addressed event'},self.actor_headers('planner'))
        await self.post('/tick',{})
        calls=[b for method,p,b in self.runtime_calls if method=='POST' and p[-1]=='inputs']
        self.assertEqual(calls[-1]['mode'],'queue')

    async def test_unsubscribed_exhaustion_still_publishes_without_respawn(self):
        async with self.http.delete(self.url+'/subscriptions/exhaustion.librarian',headers=self.headers) as r:self.assertEqual(r.status,200)
        old=await self.exhausted()
        await self.post('/tick',{});await self.post('/tick',{})
        events=await self.get('/events?stream=agent.lifecycle')
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]['type'],'context.exhausted')
        self.assertEqual(len(self.instances),2)
        self.assertFalse(any(s['id']=='exhaustion.librarian' for s in await self.get('/subscriptions')))

    async def test_respawn_is_idempotent_retains_transcript_and_revokes_old_actor(self):
        old=await self.exhausted()
        self.transcripts[old]={'format':'opencode.projected.v1','data':{'info':{'id':'generated'},'messages':[{'text':'retained generated evidence'}]}}
        await self.post('/tick',{});await self.post('/tick',{})
        self.assertEqual(len(self.instances),3)
        await self.post('/tools/list_streams',{},self.actor_headers('librarian'),status=400)
        identity=next(r for r in await self.get('/identities') if r['id']=='librarian')
        new=identity['instance'];self.assertNotEqual(new,old)
        headers={'Authorization':'Bearer '+service.tool_token(self.app['service'],new)}
        await self.post('/tools/read_previous_transcript',{},headers,status=400)
        value=await self.post('/tools/read_previous_transcript',{'index':0},headers)
        self.assertIn('retained generated evidence',str(value))
        await self.post('/tools/read_previous_transcript',{'execution':old},self.actor_headers('planner'),status=400)
        self.assertEqual(len(self.requests[new]),1)

    async def test_hold_preserves_exhaustion_without_replacement(self):
        await self.post('/identities/librarian/pause',{})
        await self.exhausted()
        await self.post('/tick',{})
        self.assertEqual(len(self.instances),2)
        events=await self.get('/events?stream=agent.lifecycle');self.assertEqual(len(events),1)

    async def test_resume_exhausted_identity_routes_replacement_and_keeps_policy(self):
        old=await self.exhausted()
        await self.post('/identities/librarian/pause',{})
        await self.post('/tick',{})
        await self.post('/identities/librarian/resume',{})
        await self.post('/tick',{})
        identity=next(r for r in await self.get('/identities') if r['id']=='librarian')
        self.assertNotEqual(identity['instance'],old)
        self.assertFalse(any(p==['instances',old,'resume'] for m,p,b in self.runtime_calls))

    async def test_stale_terminal_transcript_flag_does_not_block_readable_predecessor(self):
        old=await self.exhausted()
        self.runtime_events[0]['data']['transcript_available']=False
        self.transcripts[old]={'format':'opencode.projected.v1','data':{'messages':[{'text':'Readable predecessor'}]}}
        await self.post('/tick',{})
        self.assertEqual(len(self.instances),3)
        deliveries=await self.get('/deliveries')
        self.assertTrue(any(row['status']=='accepted' for row in deliveries))

    async def test_ephemeral_replacement_preserves_job_origin_and_message_stream(self):
        job=await self.post('/tools/spawn_ephemeral',{'text':'Generated task','id':'generated-job'},self.actor_headers('librarian'))
        old=job['id'];await self.exhausted('librarian',old)
        await self.post('/tick',{});await self.post('/tick',{})
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            retired=storage.require(db,'ephemera',old)
            replacement=storage.require(db,'ephemera',retired['successor'])
        self.assertEqual(replacement['origin'],old)
        self.assertEqual(replacement['state'],'queued')
        await self.post('/tools/send_message',{'to':old,'text':'Message addressed to the job'},self.actor_headers('planner'))
        await self.post('/tick',{})
        delivered=[(p,b) for m,p,b in self.runtime_calls if m=='POST' and p[-1]=='inputs' and p[1]==replacement['id']]
        self.assertGreaterEqual(len(delivered),2)
        self.assertEqual(delivered[-1][1]['mode'],'inject')
