"""External clients own history while sharing canonical scheduling and privacy."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from aiohttp import ClientSession
from cointos_scheduler import service, store, control_socket
from tests.scheduler.test_runtime import start


class ExternalClient(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.directory=Path(temp.name)
        cfg={'poll_seconds':.01,'backends':{'local':{'mode':'step','location':'local','model':'fixture',
              'adapter':'cointos_scheduler.control_socket','namespace':'fixture','snapshots':True}}}
        self.app=service.application(self.directory/'state',cfg,'http://unused')
        self.runner,self.url=await start(self.app);self.addAsyncCleanup(self.runner.cleanup)
        self.http=ClientSession();self.addAsyncCleanup(self.http.close)
        self.root_headers={'Authorization':'Bearer '+self.app['service']['token']}
        self.bound_headers={'Authorization':'Bearer '+service.instance_token(self.app['service'],'external')}

    async def post(self,path,body,headers=None):
        async with self.http.post(self.url+path,json=body,headers=headers or self.root_headers) as response:
            return response.status,await response.json() if response.content_type=='application/json' else await response.text()

    async def create(self,**options):
        status,value=await self.post('/instances',{'id':'external','driver':'external','backend':'local',
            'privacy':{'diagnostics':False},'station':{'directory':str(self.directory),'tools':[], 'local_only':True},**options})
        self.assertEqual(status,200,value);return value

    async def test_private_calls_keep_prompt_and_native_arrays_off_disk_and_do_not_spawn_worker(self):
        entered=asyncio.Event();release=asyncio.Event();calls=[]
        async def step(backend,owner,body,state,emit):
            calls.append((owner,backend['snapshots']))
            if state is None:
                return {'state':{'prompt':[987654321],'generated':[987654322]},'done':False,'chunks':[]}
            entered.set();await release.wait()
            await emit(json.dumps({'choices':[{'message':{'role':'assistant','content':'PUBLIC-REPLY'},'finish_reason':'stop'}]}).encode())
            return {'state':state,'done':True,'chunks':[]}
        with patch.object(service.subprocess,'Popen',side_effect=AssertionError('external must not spawn')):
            binding=await self.create();self.assertNotIn('session',binding)
        payload={'messages':[{'role':'user','content':'GENERATED-PRIVATE-CANARY'}]}
        with patch.object(service.model,'step',side_effect=step), patch.object(control_socket, 'capture_residents', return_value=[]):
            task=asyncio.create_task(self.post('/v1/chat/completions',payload,{**self.bound_headers,'X-Agent-Client':'first-window'}))
            await asyncio.wait_for(entered.wait(),1)
            self.assert_no_canary()
            release.set();status,value=await asyncio.wait_for(task,2)
            self.assertEqual(status,200,value)
            status,_=await self.post('/v1/chat/completions',payload,{**self.bound_headers,'X-Agent-Client':'second-window'})
            self.assertEqual(status,200)
            with contextlib.closing(store.connect(self.app['service']['root'])) as db:
                receipt = store.get(db, 'idle_snapshots', 'external')
                self.assertTrue(receipt['boundary'].startswith('inference:'))
        self.assertTrue(all(snapshot for _,snapshot in calls))
        self.assertNotEqual(calls[0][0],calls[-1][0])
        self.assert_no_canary()
        with contextlib.closing(store.connect(self.app['service']['root'])) as db:
            self.assertEqual(len(store.all_records(db,'inference')),2)
            self.assertTrue(all(not row.get('native') for row in store.all_records(db,'inference')))
        status,_=await self.post('/v1/chat/completions',payload)
        self.assertEqual(status,403) # Root control credential is not an inference credential.
        status,_=await self.post('/instances/external/inputs',{'text':'wrong client contract'})
        self.assertEqual(status,400)

    def assert_no_canary(self):
        for file in (self.directory/'state').rglob('*'):
            if file.is_file():
                data=file.read_bytes()
                self.assertNotIn(b'GENERATED-PRIVATE-CANARY',data)
                self.assertNotIn(b'987654321',data)
                self.assertNotIn(b'987654322',data)

    async def test_dead_creator_is_deleted_through_canonical_control_and_cache_is_retired(self):
        child=subprocess.Popen(['sleep','30']);self.addCleanup(lambda: child.poll() is None and child.kill())
        started=Path(f'/proc/{child.pid}/stat').read_text().split(') ',1)[1].split()[19]
        boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        with patch.object(control_socket,'retire') as retire:
            await self.create(client_pid=child.pid,client_started=started,client_boot=boot)
            child.terminate();await asyncio.to_thread(child.wait)
            async with asyncio.timeout(2):
                while True:
                    with contextlib.closing(store.connect(self.app['service']['root'])) as db:
                        binding=store.require(db,'instances','external')
                    if binding['state']=='deleted':break
                    await asyncio.sleep(.01)
                while not retire.called:await asyncio.sleep(.01)
            self.assertTrue(retire.call_args.args[0]['snapshots'])
            with contextlib.closing(store.connect(self.app['service']['root'])) as db:
                self.assertEqual(sum(e['kind']=='instance.delete' for e in store.events(db,'external')),1)


class CacheRetirement(unittest.TestCase):
    def test_external_client_owners_release_without_snapshot_and_without_touching_other_bindings(self):
        released=[]
        def native(config,op,**body):
            if op=='residents':return {'owners':['scope:binding','scope:binding:client:one','scope:binding-other:client:two']}
            self.assertEqual(op,'release_residents');released.extend(body['owners']);return {}
        with patch.object(control_socket,'call',side_effect=native):
            control_socket.retire({'namespace':'scope','snapshots':False},'binding')
        self.assertEqual(released,['scope:binding','scope:binding:client:one'])
