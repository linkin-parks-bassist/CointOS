"""Real native KT protocol checks against generated trees, with elicitation enabled."""
import pytest
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from cointos import knowledge, service


class UnattendedKnowledge(unittest.TestCase):
    @pytest.mark.slow
    def test_actor_access_respects_denies_and_never_elicits(self):
        executable=Path.home()/'.knowledge/.tools/kt-mcp'
        if not executable.is_file() or not shutil.which('kt'):
            self.skipTest('native knowledge tools unavailable')
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);personal=base/'agent';personal.mkdir()
            work=base/'work';work.mkdir();tree=work/'.knowledge'
            (tree/'where').mkdir(parents=True)
            (tree/'where/am').mkdir();(tree/'where/am/i.md').write_text('Generated station knowledge.')
            denied=base/'forbidden';(denied/'.knowledge').mkdir(parents=True)
            state={'config':{},'url':'http://generated','token':'fixture'}
            station=service.station_binding(state,{'directory':str(work),'forbidden_roots':[str(denied)]},
                                             'fixture',personal/'.knowledge')
            env=station['mcp']['knowledgetrees']['environment']
            self.assertEqual(env['KT_MCP_PROJECT_DIR'],str(personal))
            registry=json.loads(Path(env['KT_CONFIG']).read_text())
            self.assertEqual(registry['roots']['station']['path'],str(tree))
            self.assertFalse(registry.get('dangerously_skip_permissions',False))
            messages=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{'capabilities':{'elicitation':{}},'protocolVersion':'2025-06-18'}},
                {'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'access_request','arguments':{'root':str(tree),'reason':'Generated authorized task'}}},
                {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'read','arguments':{'address':'station:where/am/i.md'}}},
                {'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'access_request','arguments':{'root':str(denied/'.knowledge'),'reason':'Generated denial probe'}}}]
            result=subprocess.run([str(executable)],cwd=personal,env={**knowledge.environment(personal),**env},
                input=''.join(json.dumps(m)+'\n' for m in messages),capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            replies=[json.loads(line) for line in result.stdout.splitlines()]
            self.assertFalse(any(m.get('method')=='elicitation/create' for m in replies),replies)
            by_id={m['id']:m for m in replies}
            self.assertFalse(by_id[2]['result'].get('isError'),by_id[2])
            self.assertIn('Generated station knowledge.',json.dumps(by_id[3]))
            self.assertTrue(by_id[4]['result']['isError'],by_id[4])
            self.assertIn('denied',json.dumps(by_id[4]))

    def test_registry_refresh_removes_obsolete_managed_denies(self):
        with tempfile.TemporaryDirectory() as temporary:
            env=knowledge.environment(temporary,forbidden=[Path(temporary)/'old'])
            env=knowledge.environment(temporary,forbidden=[])
            registry=json.loads(Path(env['KT_CONFIG']).read_text())
            self.assertFalse(any(k.startswith('managed-deny-') for k in registry['roots']))
            self.assertEqual(registry['actors']['managed-agent'],'allow')

    def test_registry_regeneration_preserves_caller_roots_and_sets_managed_station_actor(self):
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);personal=base/'agent';personal.mkdir()
            personal_tree=personal/'.knowledge';personal_tree.mkdir()
            project=base/'repo';(project/'.knowledge').mkdir(parents=True)
            scope=personal/'knowledge-tools';scope.mkdir()
            (scope/'roots.json').write_text(json.dumps({
                'roots':{'root-caller1234':{'path':str(personal_tree),'access':'ask'}},
                'projects':{'/generated/project':{str(personal_tree):{'access':'allow','subdirectories':True}}},
                'actors':{'managed-agent':'allow'},
            }))
            env=knowledge.environment(personal,None,project=str(project),actor='alpha')
            registry=json.loads(Path(env['KT_CONFIG']).read_text())
            self.assertEqual(registry['roots']['root-caller1234'],{'path':str(personal_tree),'access':'ask'})
            self.assertEqual(registry['projects'],{'/generated/project':{str(personal_tree):{'access':'allow','subdirectories':True}}})
            self.assertEqual(registry['roots']['station'],{'path':str((project/'.knowledge').resolve()),'access':'allow'})
            self.assertEqual(registry['actors'],{'managed-agent':'allow','alpha':'allow'})
