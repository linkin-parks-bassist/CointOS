import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_events import context, knowledge, service


class InstalledKnowledge(unittest.TestCase):

    def test_native_kt_uses_same_registry_and_explicit_document_read_grants(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            global_tree = folder / 'global'
            global_tree.mkdir()
            state = {'config': {'global_tree': str(global_tree)}, 'url': 'http://generated',
                     'token': 'generated'}
            bound = service.station_binding(state, {'directory': str(folder), 'tools': []},
                                            'generated', folder / '.knowledge')
            env = bound['mcp']['knowledgetrees']['environment']
            registry = json.loads(Path(env['KT_CONFIG']).read_text())
            for name, root in knowledge.system_trees().items():
                self.assertIn(str(root), bound['knowledge_read'])
                self.assertNotIn(str(root), bound['knowledge_write'])
                self.assertEqual(registry['roots'][name], {'path': str(root), 'access': 'allow'})
