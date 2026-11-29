"""Event-local operation names cannot collide in a shared runtime command table."""
import contextlib
from pathlib import Path
import tempfile
import unittest
from agent_events import execution, storage


class ControlNamespace(unittest.IsolatedAsyncioTestCase):
    async def test_two_controllers_share_operation_name_without_lower_collision(self):
        with tempfile.TemporaryDirectory() as temp:
            controllers=[{'root':storage.initialize(Path(temp)/name)} for name in ('one','two')]
            receipts={};states={'exec_one':'idle','exec_two':'idle'}
            async def api(service,path,body=None):
                ident=path.split('/')[1]
                if '/control' in path:
                    if body['id'] in receipts and receipts[body['id']]!=(ident,body):
                        raise ValueError('control command ID reused with different action')
                    receipts[body['id']]=(ident,dict(body));states[ident]='paused'
                    return {'status':{'instance':{'id':ident,'state':states[ident]},'phase':states[ident],'requests':[],'revision':1}}
                return {'instance':{'id':ident,'state':states[ident]},'phase':states[ident],'requests':[],'revision':1}
            for svc,ident in zip(controllers,states):
                observed=await execution.control(svc,ident,'pause','manual-operation',api)
                self.assertEqual(observed['phase'],'paused')
                with contextlib.closing(storage.connect(svc['root'])) as db:
                    intent=storage.require(db,'control_intents','manual-operation')
                self.assertEqual(intent['id'],'manual-operation');self.assertEqual(intent['sequence'],1)
                self.assertEqual(receipts[intent['runtime_id']][1]['authority'],intent['authority'])
            self.assertEqual(len(receipts),2)
            self.assertEqual(len(set(receipts)),2)

    async def test_legacy_unknown_resume_ack_reconciles_without_resuming_twice(self):
        with tempfile.TemporaryDirectory() as temp:
            svc={'root':storage.initialize(Path(temp)/'events')}
            with storage.transaction(svc['root']) as db:
                intent=execution.stage_control(db,svc,'exec_one','resume','legacy-operation')
                intent.pop('runtime_id');storage.put(db,'control_intents',intent['id'],intent)
            commands=[]
            async def api(service,path,body=None):
                if body:commands.append(body)
                return {'instance':{'id':'exec_one','state':'idle','generation':7},'phase':'idle','requests':[],'revision':8,'control_sequence':1}
            observed=await execution.control(svc,'exec_one','resume','legacy-operation',api)
            self.assertEqual(observed['instance']['generation'],7);self.assertEqual(commands,[])
            with contextlib.closing(storage.connect(svc['root'])) as db:
                self.assertEqual(storage.require(db,'control_intents','legacy-operation')['state'],'applied')
