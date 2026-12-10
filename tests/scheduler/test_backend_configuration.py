"""Generated retained-state backend edits do not require GPU or native processes."""
import contextlib
import copy
import signal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from cointos_scheduler import service, store


class BackendConfiguration(unittest.IsolatedAsyncioTestCase):
    async def test_missing_restored_changed_and_held_instances_are_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {'backends': {'local': {'mode':'request','location':'local','model':'old','url':'http://127.0.0.1:1/v1'},
                                   'other': {'mode':'request','location':'local','model':'other','url':'http://127.0.0.1:2/v1'}}}
            app = service.application(Path(directory)/'state', config, 'http://127.0.0.1:1')
            svc = app['service']
            with patch.object(service, 'ensure_worker'):
                for ident, backend in [('active','local'),('held','local'),('unrelated','other')]:
                    service.create(svc, {'id':ident,'backend':backend,'station':{'directory':directory,'tools':[],'local_only':True}})
            with store.transaction(svc['root']) as db:
                held = store.require(db,'instances','held');held['state']='paused';store.put(db,'instances','held',held)
                original = store.require(db,'instances','active')
                store.put(db,'requests','pending',{'id':'pending','instance':'active','state':'running','text':'retained work'})
            saved = svc['config']['backends'].pop('local')
            # Application construction itself remains available for unrelated identities.
            service.application(svc['root'], svc['config'], svc['url'])
            with patch.object(service,'process_alive',return_value=False):
                for ident in ('active','held','unrelated'):
                    with contextlib.closing(store.connect(svc['root'])) as db:
                        inst = store.require(db,'instances',ident)
                    await service.reconcile_backend(svc,inst)
                with contextlib.closing(store.connect(svc['root'])) as db:
                    self.assertIn('configuration_error',store.require(db,'instances','active'))
                    self.assertEqual(store.require(db,'instances','held')['state'],'paused')
                    self.assertNotIn('configuration_error',store.require(db,'instances','unrelated'))
                hosted = {**saved,'location':'hosted'}
                svc['config']['backends']['local']=hosted
                await service.reconcile_backend(svc,original)
                with contextlib.closing(store.connect(svc['root'])) as db:
                    self.assertIn('requires local',store.require(db,'instances','active')['configuration_error'])
                svc['config']['backends']['local']={**saved,'model':'new'}
                for ident in ('active','held'):
                    with contextlib.closing(store.connect(svc['root'])) as db:
                        inst=store.require(db,'instances',ident)
                    await service.reconcile_backend(svc,inst)
                with contextlib.closing(store.connect(svc['root'])) as db:
                    active=store.require(db,'instances','active')
                    self.assertNotIn('configuration_error',active)
                    self.assertEqual(active['session'],original['session'])
                    self.assertEqual(active['generation'],original['generation']+1)
                    self.assertEqual(store.require(db,'instances','held')['state'],'paused')
                    self.assertEqual(store.require(db,'requests','pending')['state'],'interrupted')
                    self.assertEqual(store.require(db,'instances','unrelated')['generation'],0)

    async def test_terminal_instance_does_not_raise_configuration_alert(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {'backends': {'local': {'mode':'request','location':'local','model':'old','url':'http://127.0.0.1:1/v1'}}}
            svc = service.application(Path(directory)/'state', config, 'http://127.0.0.1:1')['service']
            with patch.object(service, 'ensure_worker'):
                service.create(svc, {'id':'dormant','backend':'local','station':{'directory':directory,'tools':[],'local_only':True}})
            with store.transaction(svc['root']) as db:
                inst = store.require(db,'instances','dormant'); inst['state']='stopped'; store.put(db,'instances','dormant',inst)
            svc['config']['backends'].pop('local')
            with contextlib.closing(store.connect(svc['root'])) as db:
                inst = store.require(db,'instances','dormant')
            with patch.object(service,'process_alive',return_value=False):
                await service.reconcile_backend(svc, inst)
            with contextlib.closing(store.connect(svc['root'])) as db:
                current = store.require(db,'instances','dormant')
                self.assertEqual(current['state'],'stopped')
                self.assertNotIn('configuration_error',current)
                self.assertFalse(any(e['kind']=='instance.configuration_error' for e in store.events(db,'dormant')))

    async def test_changed_backend_is_a_refresh_not_a_configuration_fault(self):
        """A planned model/backend edit must not raise a failure lifecycle fact."""
        with tempfile.TemporaryDirectory() as directory:
            config = {'backends': {'local': {'mode':'request','location':'local','model':'old','url':'http://127.0.0.1:1/v1'}}}
            svc = service.application(Path(directory)/'state', config, 'http://127.0.0.1:1')['service']
            with patch.object(service, 'ensure_worker'):
                service.create(svc, {'id':'live','backend':'local','station':{'directory':directory,'tools':[],'local_only':True}})
            with contextlib.closing(store.connect(svc['root'])) as db:
                inst = store.require(db,'instances','live')
            svc['config']['backends']['local']['model'] = 'new'
            with patch.object(service,'process_alive',return_value=False):
                await service.reconcile_backend(svc, inst)
            with contextlib.closing(store.connect(svc['root'])) as db:
                kinds = [e['kind'] for e in store.events(db,'live')]
                self.assertIn('instance.configuration_refresh', kinds)
                self.assertNotIn('instance.configuration_error', kinds)
                self.assertIn('instance.configuration_restored', kinds)
                self.assertNotIn('configuration_error', store.require(db,'instances','live'))
            # A real unsafe backend still emits the error kind.
            svc['config']['backends'].pop('local')
            with contextlib.closing(store.connect(svc['root'])) as db:
                inst = store.require(db,'instances','live')
            with patch.object(service,'process_alive',return_value=False):
                await service.reconcile_backend(svc, inst)
            with contextlib.closing(store.connect(svc['root'])) as db:
                kinds = [e['kind'] for e in store.events(db,'live')]
                self.assertIn('instance.configuration_error', kinds)
                self.assertEqual(store.require(db,'instances','live')['configuration_error'],
                                 'configured backend is unavailable')

    async def test_changed_backend_reaps_old_worker_before_releasing_gate(self):
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as directory:
            config={'backends':{'local':{'mode':'request','location':'local','model':'old','url':'http://127.0.0.1:1/v1'}}}
            svc=service.application(Path(directory)/'state',config,'http://127.0.0.1:1')['service']
            with patch.object(service,'ensure_worker'):
                service.create(svc,{'id':'one','backend':'local','station':{'directory':directory,'tools':[]}})
            with store.transaction(svc['root']) as db:
                inst=store.require(db,'instances','one');inst.update(pid=987654,process_started='fixture');store.put(db,'instances','one',inst)
            svc['config']['backends']['local']['model']='new'
            child=MagicMock();svc['children']['one']=child
            def killed(pid, sig):
                with contextlib.closing(store.connect(svc['root'])) as db:
                    self.assertIn('configuration_error',store.require(db,'instances','one'))
            with patch.object(service,'process_alive',side_effect=[True,False]),patch.object(service.os,'killpg',side_effect=killed) as kill:
                await service.reconcile_backend(svc,inst)
            self.assertEqual([item.args[1] for item in kill.call_args_list],[signal.SIGTERM,signal.SIGKILL])
            child.wait.assert_called_once()
            with contextlib.closing(store.connect(svc['root'])) as db:
                updated=store.require(db,'instances','one')
                self.assertNotIn('configuration_error',updated)
                self.assertEqual(updated['generation'],1)
