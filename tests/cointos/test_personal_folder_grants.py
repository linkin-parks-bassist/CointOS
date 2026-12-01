"""An owned personal folder is writable independently of cwd and native KT tooling."""
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from cointos import service
from cointos_scheduler import worker


class PersonalFolderGrants(unittest.TestCase):
    def test_only_owned_folder_is_added_without_granting_home_or_protected_siblings(self):
        with tempfile.TemporaryDirectory(prefix='generated-personal-grants-') as temp:
            home=Path(temp);workspace=home/'Projects';workspace.mkdir();personal=home/'.local/share/agents/agent';private=personal/'.knowledge';private.mkdir(parents=True)
            protected=home/'Personal';protected.mkdir()
            state={'root':home/'events','url':'http://generated','token':'generated','config':{'protected_roots':[{'path':str(protected),'allowed_identity':'personal'}]}}
            binding=service.station_binding(state,{'directory':str(home),'filesystem_roots':[str(workspace)],'tools':['read','write'],'knowledge':False},'execution',private,lineage=['agent'])
            self.assertIn(str(personal),binding['knowledge_write']);self.assertIn(str(personal),binding['knowledge_read'])
            self.assertNotIn(str(home),binding['knowledge_write']);self.assertNotIn(str(protected),binding['knowledge_write'])
            settings=worker.settings({'backend':'local','station':binding},'http://generated','generated',{'backends':{'local':{}}})
            self.assertEqual(settings['permission']['external_directory'][str(personal/'**')],'allow')
            code = """from pathlib import Path
import sys
from cointos_scheduler.confinement import restrict
own, denied = map(Path, sys.argv[1:])
restrict([str(own)], {'trees':[str(own)]})
(own/'generated.txt').write_text('generated')
assert (own/'generated.txt').read_text() == 'generated'
try: (denied/'forbidden.txt').write_text('must not write')
except PermissionError: pass
else: raise AssertionError('protected sibling became writable')
"""
            child=subprocess.run([sys.executable,'-B','-c',code,str(personal),str(protected)],cwd=home,capture_output=True,text=True)
            self.assertEqual(child.returncode,0,child.stderr)

            with self.assertRaisesRegex(ValueError,'protected'):
                service.station_binding(state,{'directory':str(home),'filesystem_roots':[str(workspace)],'tools':['write'],'knowledge':False},'execution',protected/'.knowledge',lineage=['agent'])
