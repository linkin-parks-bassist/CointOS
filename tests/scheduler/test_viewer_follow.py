"""Generated viewer replacement/quit behavior, without a native agent or inference."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch
from cointos_scheduler import viewer


class ViewerFollow(unittest.TestCase):
    def test_replaces_client_when_server_changes_and_user_quit_exits(self):
        with tempfile.TemporaryDirectory(prefix='generated-viewer-') as temp:
            root=Path(temp);(root/'controller.json').write_text(json.dumps({'url':'http://generated','config':{}}));(root/'token').write_text('generated')
            directory=root/'instances'/'one';directory.mkdir(parents=True);(directory/'password').write_text('generated')
            base={'id':'one','state':'idle','session':'ses_preserved','station':{'directory':str(root)}}
            old={**base,'server_url':'http://old','server_pid':1};new={**base,'server_url':'http://new','server_pid':2}
            first=Mock();first.poll.return_value=None
            second=Mock();second.poll.side_effect=[0,0]
            inline={'theme':'generated-theme','session':{'thinking':'hide','scrollbar':True}}
            with patch.dict(viewer.os.environ,{'OPENCODE_CLI_CONFIG_CONTENT':json.dumps(inline),'XDG_CONFIG_HOME':'/generated/normal-desktop'}),patch.object(viewer.client,'call',side_effect=[old,new]) as call,patch.object(viewer.worker,'binary',return_value='/generated/opencode'),patch.object(viewer.worker,'native') as native,patch.object(viewer.worker,'environment',return_value={}),patch.object(viewer,'desktop_environment',side_effect=lambda env:env),patch.object(viewer.subprocess,'Popen',side_effect=[first,second]) as popen,patch.object(viewer.time,'sleep'):
                viewer.attach(root,'one')
            self.assertEqual(call.call_count,2)
            self.assertEqual(native.call_count,2)
            self.assertEqual([x.args[0][2] for x in popen.call_args_list],['http://old','http://new'])
            self.assertTrue(all(x.args[0][-1]=='ses_preserved' for x in popen.call_args_list))
            first.terminate.assert_called_once();second.terminate.assert_not_called()
            for invocation in popen.call_args_list:
                env=invocation.kwargs['env']
                self.assertEqual(json.loads(env['OPENCODE_CLI_CONFIG_CONTENT']),
                                 {'theme':'generated-theme','session':{'thinking':'show','scrollbar':True,
                                                                      'grouping':'none','verbosity':'high'},
                                  'tabs':{'mode':'off'}})
                self.assertEqual(env['XDG_CONFIG_HOME'],'/generated/normal-desktop')
                for key, name in [('XDG_STATE_HOME','viewer-state'), ('XDG_DATA_HOME','viewer-data'),
                                  ('XDG_CACHE_HOME','viewer-cache')]:
                    self.assertEqual(env[key],str(directory/name))
                    self.assertTrue((directory/name).is_dir())
                    self.assertEqual((directory/name).stat().st_mode & 0o777,0o700)
                self.assertEqual(env['OPENCODE_PASSWORD'],'generated')
            self.assertEqual(inline['session']['thinking'],'hide')

    def test_viewer_only_receives_selected_desktop_variables(self):
        with patch.object(viewer.subprocess,'check_output',return_value='DISPLAY=:9\nWAYLAND_DISPLAY=wayland-generated\nXDG_RUNTIME_DIR=/run/generated\nSECRET=not-copied\n'):
            result=viewer.desktop_environment({'PATH':'/usr/bin','agent':'unchanged'})
        self.assertEqual(result['DISPLAY'],':9');self.assertEqual(result['WAYLAND_DISPLAY'],'wayland-generated')
        self.assertNotIn('SECRET',result);self.assertEqual(result['agent'],'unchanged')
        self.assertIn('/.local/bin',result['PATH'])

    def test_restarts_client_after_unexpected_exit_or_stop_resume_same_endpoint(self):
        for stopped in (False,True):
            with self.subTest(stopped=stopped),tempfile.TemporaryDirectory(prefix='generated-viewer-recovery-') as temp:
                root=Path(temp);(root/'controller.json').write_text(json.dumps({'url':'http://generated','config':{}}));(root/'token').write_text('generated')
                directory=root/'instances'/'one';directory.mkdir(parents=True);(directory/'password').write_text('generated')
                instance={'id':'one','state':'idle','session':'same','station':{'directory':str(root)},'server_url':'http://same','server_pid':1}
                observations=[instance,{**instance,'state':'stopped'},instance] if stopped else [instance,instance]
                first=Mock();first.poll.return_value=None if stopped else 1
                second=Mock();second.poll.side_effect=[0,0]
                with patch.object(viewer.client,'call',side_effect=observations),patch.object(viewer.worker,'binary',return_value='/generated/opencode'),patch.object(viewer.worker,'native'),patch.object(viewer.worker,'environment',return_value={}),patch.object(viewer,'desktop_environment',side_effect=lambda env:env),patch.object(viewer.subprocess,'Popen',side_effect=[first,second]) as popen,patch.object(viewer.time,'sleep'):
                    viewer.attach(root,'one')
                self.assertEqual(popen.call_count,2)

    def test_completed_job_closes_existing_client_without_reconnecting(self):
        with tempfile.TemporaryDirectory(prefix='generated-completed-viewer-') as temp:
            root=Path(temp);(root/'controller.json').write_text(json.dumps({'url':'http://generated','config':{}}));(root/'token').write_text('generated')
            directory=root/'instances'/'job';directory.mkdir(parents=True);(directory/'password').write_text('generated')
            running={'id':'job','state':'running','session':'preserved','station':{'directory':str(root)},'server_url':'http://generated-native','server_pid':1}
            process=Mock();process.poll.return_value=None
            with patch.object(viewer.client,'call',side_effect=[running,{**running,'state':'complete'}]),patch.object(viewer.worker,'binary',return_value='/generated/opencode'),patch.object(viewer.worker,'native') as native,patch.object(viewer,'desktop_environment',side_effect=lambda env:env),patch.object(viewer.subprocess,'Popen',return_value=process) as launch,patch.object(viewer.time,'sleep'):
                viewer.attach(root,'job')
            launch.assert_called_once();native.assert_called_once();process.terminate.assert_called_once()
