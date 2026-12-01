import tempfile
import unittest
from pathlib import Path
from cointos import service, storage
from cointos.importers import cursor_snapshot
import json

class CleanTransfer(unittest.TestCase):
    def test_clean_station_has_event_tools_without_knowledge_access(self):
        binding = service.station_binding({'root': Path('/generated'), 'url':'http://generated', 'token':'generated'},
            {'directory':'/generated/work','tools':[],'knowledge':False}, 'generated', Path('/generated/private/.knowledge'))
        self.assertEqual(set(binding['mcp']), {'cointos'})
        # No knowledge MCP: only public system docs and the agent's own folder are reachable.
        from cointos import knowledge
        self.assertEqual(set(binding.get('knowledge_read', [])),
                         {*(str(root) for root in knowledge.system_trees().values()), '/generated/private'})
        self.assertEqual(binding.get('knowledge_write'), ['/generated/private'])

    def test_cursor_transfer_excludes_history_and_refuses_unresolved_delivery(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = storage.initialize(temporary)
            bundle = root / 'bundle.json'
            bundle.write_text(json.dumps({'sources':[{'id':'telegram'}], 'history_events':[]}))
            with storage.transaction(root) as db:
                storage.put(db, 'cursors', 'telegram', {'offset':123})
                db.execute("INSERT INTO deliveries VALUES('d','e','a','s','pending',NULL,NULL)")
            with self.assertRaisesRegex(ValueError,'unresolved'):
                cursor_snapshot.export(str(root),str(bundle))
            with storage.transaction(root) as db:
                db.execute("UPDATE deliveries SET status='accepted'")
            result = cursor_snapshot.export(str(root),str(bundle))
            self.assertEqual(result['cursor_seeds'], {'telegram':{'offset':123}})
            self.assertEqual(result['history_events'], [])
            bundle.write_text(json.dumps({'history_events':[{'text':'generated excluded history'}]}))
            with self.assertRaisesRegex(ValueError,'historical'):
                cursor_snapshot.export(str(root),str(bundle))
