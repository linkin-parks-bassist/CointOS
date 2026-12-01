"""Real OpenCode form cancellation against generated state; no inference/GPU."""
import pytest
from pathlib import Path
import tempfile
import unittest
import uuid
from cointos_scheduler import worker, processes

pytestmark = pytest.mark.slow


@unittest.skipUnless((Path.home()/'.opencode/bin/opencode').is_file(),'native OpenCode unavailable')
class UnattendedForms(unittest.TestCase):
    def test_pending_native_form_is_cancelled_without_touching_answered_forms(self):
        with tempfile.TemporaryDirectory(prefix='generated-unattended-form-') as temporary:
            root=Path(temporary);session='ses_'+uuid.uuid4().hex
            instance={'id':'generated','session':session,'backend':'fixture',
                      'station':{'directory':temporary,'tools':['*']}}
            process,url,_=worker.launch(root,instance,{'backends':{'fixture':{}},'startup_seconds':20},
                                        'http://127.0.0.1:9','generated-unused')
            try:
                password=(root/'password').read_text()
                worker.native(url,password,'session',{'id':session,'title':'Generated form fixture','directory':temporary},timeout=5)
                path='session/'+session+'/form'
                fields=[{'key':'choice','type':'string','options':[{'value':'yes','label':'Yes'}]}]
                pending=worker.native(url,password,path,{'title':'Generated input request','fields':fields},timeout=5)['data']
                answered=worker.native(url,password,path,{'title':'Generated answered request','fields':fields},timeout=5)['data']
                worker.native(url,password,path+'/'+answered['id']+'/reply',{'answer':{'choice':'yes'}},timeout=5)
                self.assertEqual(worker.cancel_unattended_forms(url,password,session),[pending['id']])
                state=worker.native(url,password,path+'/'+pending['id'],timeout=5)['data']['state']
                self.assertEqual(state['status'],'cancelled')
                self.assertIn('unattended',state['message'])
                state=worker.native(url,password,path+'/'+answered['id'],timeout=5)['data']['state']
                self.assertEqual(state['status'],'answered')
                self.assertEqual(worker.cancel_unattended_forms(url,password,session),[])
            finally:
                processes.stop(process.pid,process=process)
