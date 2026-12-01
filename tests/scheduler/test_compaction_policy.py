import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from cointos_scheduler import service, worker

class Compaction(unittest.TestCase):
    def test_default_on_and_only_local_disable(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)
            config={'backends':{'remote':{'mode':'request','location':'hosted','url':'http://fixture/v1','model':'generated'},'local':{'mode':'request','location':'local','url':'http://fixture/v1','model':'generated'}}}
            app=service.application(path/'state',config,'http://fixture')
            body={'id':'generated','backend':'remote','station':{'directory':temporary,'tools':[]}}
            with patch.object(service,'ensure_worker'):
                with self.assertRaisesRegex(ValueError,'only local'):service.create(app['service'],{**body,'compaction':False})
                with self.assertRaises(ValueError):service.create(app['service'],{**body,'compaction':'off'})
                local=service.create(app['service'],{**body,'backend':'local','compaction':False})
                self.assertFalse(worker.settings(local,'http://fixture','generated',config)['compaction']['auto'])
                remote=service.create(app['service'],{**body,'id':'remote'})
                self.assertTrue(worker.settings(remote,'http://fixture','generated',config)['compaction']['auto'])
