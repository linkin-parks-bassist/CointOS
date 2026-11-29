import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from agent_events import handoff, sources, bundles, storage, transports

class Guards(unittest.TestCase):
    def test_missing_or_foreign_ownership_does_not_stop_any_service(self):
        with tempfile.TemporaryDirectory() as temporary:
            marker=Path(temporary)/'owner'
            config={'identity':'agent','source_unit':'old','target_units':['runtime','events'],'marker':str(marker),'dropin':str(marker)+'.conf'}
            with patch.object(handoff,'systemctl') as stop:
                with self.assertRaises(FileNotFoundError):handoff.rollback(config,lambda *a:[])
                marker.write_text(json.dumps({'identity':'different','event_seq':0}))
                with self.assertRaises(ValueError):handoff.rollback(config,lambda *a:[])
                stop.assert_not_called()

    def test_non_source_event_after_transfer_refuses_rollback(self):
        with tempfile.TemporaryDirectory() as temporary:
            marker=Path(temporary)/'owner'
            config={'identity':'agent','source_unit':'old','target_units':['runtime','events'],'marker':str(marker),'dropin':str(marker)+'.conf'}
            marker.write_text(json.dumps({**{k:config[k] for k in ('identity','source_unit','target_units')},'event_seq':3}))
            def api(component,path):return [{'seq':4,'publisher':'mailbox:client'}] if path=='events' else []
            with patch.object(handoff,'systemctl') as stop:
                with self.assertRaisesRegex(ValueError,'reconciliation'):handoff.rollback(config,api)
                stop.assert_not_called()

    def test_chatless_update_is_retained_but_not_routed_to_chat_subscription(self):
        response=MagicMock();response.read.return_value=json.dumps({'ok':True,'result':[{'update_id':7,'poll_answer':{'user':{'id':1},'poll_id':'generated'}}]}).encode()
        with patch('agent_events.telegram.credentials',return_value='generated'), patch.object(sources.urllib.request,'urlopen') as request:
            request.return_value.__enter__.return_value=response
            events,cursor=sources.telegram({'bot':'generated','allowed_users':[1],'allowed_chats':[2]},None,0)
        self.assertEqual(events[0]['type'],'telegram.unbound_chat')
        self.assertEqual(events[0]['payload']['route'],'unbound')
        self.assertEqual(cursor,{'offset':8})

    def test_bad_cursor_rejected_before_any_import_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            bundle={'format':'agent-events.bundle.v1','identity':{'id':'agent','station':'desk','backend':'fake'},
                    'station':{'id':'desk','directory':temporary},'cursor_seeds':{'absent':{}}}
            with self.assertRaisesRegex(ValueError,'cursor'):bundles.validate(bundle,{}, {'fake':{'location':'local'}})

class Planning(unittest.IsolatedAsyncioTestCase):
    async def test_bad_plan_is_terminal_without_external_attempt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=storage.initialize(temporary)
            with storage.transaction(root) as db:
                storage.put(db,'sinks','out',{'id':'out','module':'generated'})
                db.execute("INSERT INTO deliveries VALUES('d','e','a','s','pending',NULL,NULL)")
            adapter=MagicMock();adapter.plan.side_effect=ValueError('generated malformed payload')
            with patch.object(transports.importlib,'import_module',return_value=adapter):
                await transports.deliver({'root':root},{'id':'d'},{'sink':'out'},{},None)
            with storage.connect(root) as db:
                self.assertEqual(db.execute("SELECT status FROM deliveries WHERE id='d'").fetchone()[0],'failed')
            adapter.execute.assert_not_called()
