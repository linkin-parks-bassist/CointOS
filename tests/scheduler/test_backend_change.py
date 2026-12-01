import contextlib
import tempfile
import unittest
from cointos_scheduler import service, store


class BackendChange(unittest.TestCase):
    def test_explicit_stopped_change_preserves_session_and_replays(self):
        with tempfile.TemporaryDirectory() as directory:
            root=store.initialize(directory)
            config={'backends':{'hosted':{'mode':'request','location':'hosted','url':'https://example.invalid','model':'a'},
                                'local':{'mode':'request','location':'local','url':'http://localhost','model':'b'}}}
            instance={'id':'x','state':'stopped','session':'ses_same','backend':'hosted','station':{},'compaction':True,'fingerprint':'creation'}
            with store.transaction(root) as db:store.put(db,'instances','x',instance)
            svc={'root':root,'config':config}
            body={'id':'switch','backend':'local'}
            result=service.rebind(svc,'x',body)
            self.assertEqual(result['session'],'ses_same')
            self.assertEqual(result['fingerprint'],'creation')
            self.assertEqual(result['backend'],'local')
            self.assertEqual(result['generation'],1)
            with store.transaction(root) as db:
                result['state']='idle';store.put(db,'instances','x',result)
            replay = service.rebind(svc,'x',body)
            self.assertEqual(replay['state'],'idle')
            self.assertEqual(replay['generation'],1)
            with self.assertRaises(ValueError):service.rebind(svc,'x',{'id':'switch','backend':'hosted'})
            with self.assertRaises(ValueError):service.rebind(svc,'x',{'id':'other','backend':'hosted'})

    def test_private_station_cannot_move_hosted(self):
        with tempfile.TemporaryDirectory() as directory:
            root=store.initialize(directory)
            with store.transaction(root) as db:
                store.put(db,'instances','x',{'id':'x','state':'stopped','station':{'local_only':True}})
            with self.assertRaises(ValueError):
                service.rebind({'root':root,'config':{'backends':{'remote':{'location':'hosted'}}}},'x',{'id':'m','backend':'remote'})

    def test_station_repair_keeps_unfinished_request_and_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root=store.initialize(directory)
            config={'backends':{'local':{'mode':'request','location':'local','url':'http://localhost','model':'fixture'}}}
            request={'id':'pending','instance':'x','state':'interrupted','text':'generated unfinished task'}
            with store.transaction(root) as db:
                store.put(db,'instances','x',{'id':'x','state':'stopped','session':'same','backend':'local','station':{'directory':directory,'tools':[]}})
                store.put(db,'requests','pending',request)
            result=service.rebind({'root':root,'config':config},'x',{'id':'repair','backend':'local','station':{'directory':directory,'tools':['*']}})
            self.assertEqual(result['session'],'same')
            self.assertEqual(result['station']['tools'],['*'])
            with contextlib.closing(store.connect(root)) as db:
                self.assertEqual(store.get(db,'requests','pending'),request)
