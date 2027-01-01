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

    def test_actor_policy_preserves_authorized_per_root_overrides_and_enforces_forbidden(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            personal = base / 'agent'
            scope = personal / 'knowledge-tools'
            scope.mkdir(parents=True)
            allowed_root = str((base / 'shared').resolve())
            denied_root = str((base / 'secret').resolve())
            station_forbidden = str((base / 'station-forbid').resolve())
            (scope / 'roots.json').write_text(json.dumps({
                'roots': {}, 'projects': {},
                'actors': {
                    'alpha': {
                        'default': 'ask',
                        'roots': {allowed_root: 'allow', denied_root: 'deny'},
                    },
                },
            }))
            env = knowledge.environment(personal, None, actor='alpha', forbidden=[station_forbidden])
            registry = json.loads(Path(env['KT_CONFIG']).read_text())
            self.assertEqual(registry['actors']['alpha'], {
                'default': 'ask',
                'roots': {
                    allowed_root: 'allow',
                    denied_root: 'deny',
                    station_forbidden: 'deny',
                },
            })
            # Removing station_forbidden drops only the managed deny and keeps user overrides intact.
            env = knowledge.environment(personal, None, actor='alpha', forbidden=[])
            registry = json.loads(Path(env['KT_CONFIG']).read_text())
            self.assertEqual(registry['actors']['alpha'], {
                'default': 'ask',
                'roots': {allowed_root: 'allow', denied_root: 'deny'},
            })

            # Per-root-only actor dict (no 'default') preserves omitted 'default', and
            # explicit 'ask'/'deny' overrides survive on_demand_roots refresh.
            revoked_root = str((base / 'revoked').resolve())
            fresh_on_demand = str((base / 'ondemand').resolve())
            (scope / 'roots.json').write_text(json.dumps({
                'roots': {}, 'projects': {},
                'actors': {
                    'beta': {'roots': {allowed_root: 'allow', revoked_root: 'ask'}},
                },
            }))
            env_beta = knowledge.environment(
                personal, None, actor='beta',
                on_demand_roots=[revoked_root, fresh_on_demand],
            )
            reg_beta = json.loads(Path(env_beta['KT_CONFIG']).read_text())
            self.assertNotIn('default', reg_beta['actors']['beta'])
            self.assertEqual(reg_beta['actors']['beta'], {
                'roots': {
                    allowed_root: 'allow',
                    revoked_root: 'ask',
                    fresh_on_demand: 'allow-on-demand',
                },
            })

    def test_worker_environment_binds_kt_env_consistently_with_mcp(self):
        from cointos_scheduler import worker
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            inst_dir = base / 'inst'
            inst_dir.mkdir()
            (inst_dir / 'password').write_text('pw')
            kt_env = {
                'KT_ACTOR': 'alpha',
                'KT_CONFIG': str(base / 'roots.json'),
                'KT_GLOBAL_ROOT': str(base / 'global'),
                'KT_ACCESS_STATE_DIR': str(base / 'access'),
                'KT_MCP_PROJECT_DIR': str(base / 'agent'),
            }
            instance = {
                'id': 'inst_1',
                'backend': 'b1',
                'lifetime': 'job',
                'station': {
                    'directory': str(base),
                    'mcp': {'knowledgetrees': {'type': 'local', 'environment': kt_env}},
                },
            }
            config = {'backends': {'b1': {'mode': 'opencode', 'provider': 'p', 'model': 'm'}}}
            env = worker.environment(inst_dir, instance, config)
            for key in ('KT_ACTOR', 'KT_CONFIG', 'KT_GLOBAL_ROOT', 'KT_ACCESS_STATE_DIR'):
                self.assertEqual(env[key], kt_env[key])
            # Disabled knowledge strips inherited KT env vars.
            instance_no_kt = {**instance, 'station': {'directory': str(base), 'knowledge': False, 'mcp': instance['station']['mcp']}}
            env_no_kt = worker.environment(inst_dir, instance_no_kt, config)
            for key in ('KT_ACTOR', 'KT_CONFIG', 'KT_GLOBAL_ROOT', 'KT_ACCESS_STATE_DIR'):
                self.assertNotIn(key, env_no_kt)
