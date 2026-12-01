"""Canonical execution existence survives lost create ACKs and binding drift."""
import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from cointos import lifecycle, service, storage as dbs
from tests.cointos.test_lifecycle_hardening import _make_service, _seed_identity, _execution


def status(ident):
    return {'instance':{'id':ident,'state':'idle','session':'generated-retained'},
            'phase':'idle','revision':1,'requests':[]}


class CreationAcknowledgementRecovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='generated-create-ack-')
        self.svc=_make_service(Path(self.temp.name))
        self.root=self.svc['root']
        self.identity=_seed_identity(self.root,state='creating')
        with dbs.transaction(self.root) as db:
            row=dbs.require(db,'identities','alice');row['admission']='creating'
            dbs.put(db,'identities','alice',row)

    def tearDown(self):self.temp.cleanup()

    def identity_row(self):
        with contextlib.closing(dbs.connect(self.root)) as db:return dbs.get(db,'identities','alice')

    async def test_existing_execution_skips_changed_payload_and_missing_current_station(self):
        with dbs.transaction(self.root) as db:db.execute("DELETE FROM objects WHERE kind='stations'")
        api=AsyncMock(return_value=status(self.identity['instance']))
        with patch.object(service,'runtime',api),patch.object(service,'_identity_instance_payload',side_effect=AssertionError('must not recompute')):
            await service.reconcile_creating_identities(self.svc)
        self.assertEqual(self.identity_row()['admission'],'accepted')
        self.assertEqual(self.identity_row()['instance'],self.identity['instance'])
        self.assertEqual(api.await_count,1)
        self.assertTrue(api.call_args.args[1].endswith('/status'))

    async def test_status_400_is_unknown_and_preserves_creating_identity(self):
        api=AsyncMock(side_effect=ValueError('HTTP 400: status rejected'))
        with patch.object(service,'runtime',api):await service.reconcile_creating_identities(self.svc)
        row=self.identity_row();self.assertIsNotNone(row)
        self.assertEqual(row['admission'],'creating');self.assertIn('HTTP 400',row['error'])
        self.assertEqual(api.await_count,1)

    async def test_create_400_after_lower_commit_does_not_delete_then_adopts_without_recreate(self):
        existing=False;creates=0
        async def api(controller,path,body=None):
            nonlocal existing,creates
            if path.endswith('/status'):
                if existing:return status(self.identity['instance'])
                raise ValueError('HTTP 404: instance absent')
            if path=='instances':
                creates+=1;existing=True
                raise ValueError('HTTP 400: create acknowledgement inconsistent')
            raise AssertionError(path)
        with patch.object(service,'runtime',side_effect=api),patch.object(service,'_identity_instance_payload',return_value={'id':self.identity['instance']}):
            await service.reconcile_creating_identities(self.svc)
        self.assertIsNotNone(self.identity_row())
        with patch.object(service,'runtime',side_effect=api),patch.object(service,'_identity_instance_payload',side_effect=AssertionError('drifted binding')):
            await service.reconcile_creating_identities(self.svc)
        self.assertEqual(creates,1);self.assertEqual(self.identity_row()['admission'],'accepted')

    async def test_permanent_create_refusal_cleans_only_after_fresh_404(self):
        paths=[]
        async def api(controller,path,body=None):
            paths.append(path)
            raise ValueError('HTTP 404: absent' if path.endswith('/status') else 'HTTP 400: invalid creation')
        with patch.object(service,'runtime',side_effect=api),patch.object(service,'_identity_instance_payload',return_value={'id':self.identity['instance']}):
            await service.reconcile_creating_identities(self.svc)
        self.assertIsNone(self.identity_row())
        self.assertEqual(sum(path.endswith('/status') for path in paths),2)

    async def test_direct_create_lost_ack_retains_and_retry_adopts_before_binding_rebuild(self):
        body = {'id': 'new-agent', 'station': 'desk', 'backend': 'local'}
        committed = None
        creates = 0

        async def api(controller, path, payload=None):
            nonlocal committed, creates
            if path == 'capabilities':
                return {'execution_protocol': 2, 'input_modes': ['inject', 'queue'],
                        'execution_status_versions': [1], 'control_protocol': 1}
            if path == 'backends':
                return {'local': {'location': 'local'}}
            if path == 'instances':
                creates += 1
                committed = payload['id']
                raise ConnectionError('create acknowledgement lost after commit')
            if path.endswith('/status'):
                if committed is None:
                    raise ValueError('HTTP 404: instance not found')
                self.assertEqual(path, 'instances/' + committed + '/status')
                return status(committed)
            raise AssertionError(path)

        with patch.object(service, 'runtime', side_effect=api), \
             patch.object(service.event_context, 'register', return_value=None), \
             patch.object(service, 'init_knowledge', side_effect=lambda folder: folder / '.knowledge'), \
             patch.object(service, 'station_binding', return_value={}):
            with self.assertRaisesRegex(ConnectionError, 'acknowledgement lost'):
                await service.identity_create(self.svc, body)
        with contextlib.closing(dbs.connect(self.root)) as db:
            pending = dbs.get(db, 'identities', body['id'])
        self.assertIsNotNone(pending)
        self.assertEqual(pending['instance'], committed)
        with patch.object(service, 'runtime', side_effect=api), \
             patch.object(service, 'station_binding', side_effect=AssertionError('must not rebuild committed binding')), \
             patch.object(service, '_identity_instance_payload', side_effect=AssertionError('must not rebuild committed payload')):
            adopted = await service.identity_create(self.svc, body)
        self.assertEqual(adopted['state'], 'active')
        self.assertEqual(adopted['instance'], committed)
        self.assertEqual(creates, 1)

    async def persistent_respawn(self, status_error=None):
        old=self.identity['instance'];new='generated_replacement'
        with dbs.transaction(self.root) as db:
            identity=dbs.require(db,'identities','alice');identity.update(state='active',admission='accepted')
            dbs.put(db,'identities','alice',identity)
        event=service.publish(self.svc,{'stream':'agent.lifecycle','type':'context.exhausted',
            'payload':{'kind':'persistent','identity':'alice','execution':old},'id':'generated-exhaustion'},'runtime')
        with dbs.transaction(self.root) as db:
            dbs.put(db,'respawns',event['id'],{'id':event['id'],'execution':new,'previous':old,'state':'creating','compaction':True})
            row=dict(db.execute('SELECT * FROM deliveries WHERE event=?',(event['id'],)).fetchone())
            subscription=dbs.require(db,'subscriptions',row['subscription'])
            db.execute("DELETE FROM objects WHERE kind='stations'")
        calls=[]
        async def api(controller,path,body=None):
            calls.append((path,body))
            if path=='instances/'+old:return {'id':old,'state':'exhausted','exhausted':True,'backend':'local'}
            if path=='instances/'+old+'/requests':return []
            if path=='instances/'+old+'/transcript':return {'format':'generated','data':{'info':{},'messages':[]}}
            if path=='instances/'+new+'/status':
                if status_error:raise status_error
                return status(new)
            if path=='instances/'+new+'/inputs':return {'id':body['id'],'state':'queued'}
            if path=='instances/'+old+'/stop':return {'id':old,'state':'stopped'}
            raise AssertionError('unexpected create or binding operation: '+path)
        binding=AsyncMock(side_effect=AssertionError('binding recomputed after lower creation'))
        with patch.object(lifecycle.context,'configuration',return_value=({'compaction':True},'')),patch.object(lifecycle.context,'packet',return_value={'text':'generated recovery','context':{'version':1}}):
            if status_error:
                with self.assertRaisesRegex(ValueError,'HTTP 400'):
                    await lifecycle.respawn(self.svc,row,event,subscription,api,AsyncMock(),binding,_execution)
            else:
                await lifecycle.respawn(self.svc,row,event,subscription,api,AsyncMock(),binding,_execution)
        return new,calls,binding

    async def test_persistent_respawn_adopts_existing_lower_without_current_binding(self):
        new,calls,binding=await self.persistent_respawn()
        self.assertEqual(self.identity_row()['instance'],new)
        binding.assert_not_called()
        self.assertFalse(any(path=='instances' for path,_ in calls))

    async def test_persistent_respawn_400_status_is_not_absence(self):
        _,calls,binding=await self.persistent_respawn(ValueError('HTTP 400: status rejected'))
        self.assertEqual(self.identity_row()['instance'],self.identity['instance'])
        binding.assert_not_called()
        self.assertFalse(any(path=='instances' for path,_ in calls))
