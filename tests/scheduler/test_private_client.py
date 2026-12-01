"""Private launcher storage, restricted credentials and crash cleanup using generated fixtures."""
import pytest
import contextlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
from cointos_scheduler import private_session


class PrivateClient(unittest.TestCase):
    def test_help_and_denied_flags_do_not_contact_runtime(self):
        with mock.patch.object(private_session,'call',side_effect=AssertionError('unexpected service call')):
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as exit:
                private_session.main(['--help'])
            self.assertEqual(exit.exception.code,0)
            for flag in ('--model','--continue','--session','--attach','--resume','attach','serve','service'):
                with self.assertRaises(SystemExit):private_session.main([flag])

    def test_environment_preserves_tools_but_confines_state_and_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)
            settings={'mcp':{'servers':{'playwright':{'command':['node','fixture.mjs']}}},
                      'permissions':{'edit':'allow'},'providers':{'hosted':{'settings':{'apiKey':'HOSTED-FIXTURE'}}}}
            with mock.patch.object(private_session,'configured_settings',return_value=settings), mock.patch.object(private_session,'configured_cli',return_value={}), mock.patch.dict(os.environ,{'OPENCODE_CONFIG_CONTENT':'{"model":"hosted/fixture"}'}):
                env=private_session.environment(directory,'http://127.0.0.1:4212','BOUND-FIXTURE','fixture',context=131072,output=8192)
            self.assertEqual(env['OPENCODE_DB'],':memory:');self.assertNotIn('OPENCODE_CONFIG_CONTENT',env)
            self.assertEqual(env['TMPDIR'],str(directory/'tmp'))
            config=json.loads((directory/'opencode.json').read_text())
            self.assertEqual(set(config['providers']),{'runtime-local'})
            provider=config['providers']['runtime-local']
            self.assertEqual(provider['settings']['apiKey'],'BOUND-FIXTURE')
            self.assertEqual(provider['models']['default']['limit'],{'context':131072,'output':8192})
            self.assertEqual(config['permissions'],{'edit':'allow'})
            command=config['mcp']['servers']['playwright']['command']
            self.assertIn(str(directory/'browser-profile'),command);self.assertIn(str(directory/'browser-output'),command)
            self.assertEqual((directory/'opencode.json').stat().st_mode&0o777,0o600)
            self.assertEqual((directory/'data/opencode/log/opencode.log').resolve(),Path('/dev/null'))
            self.assertNotIn('HOSTED-FIXTURE',(directory/'opencode.json').read_text())

    @pytest.mark.slow
    def test_cleanup_after_launcher_crash_kills_child_and_removes_tmpfs_even_when_runtime_is_offline(self):
        with tempfile.TemporaryDirectory(prefix='cointos-private-',dir='/dev/shm') as temp:
            directory=Path(temp);(directory/'sensitive-fixture').write_text('generated')
            read,write=os.pipe();os.close(write)
            with mock.patch.object(private_session.os,'killpg') as kill, mock.patch.object(private_session,'call',side_effect=OSError('offline')):
                private_session._cleanup(read,1234,temp,'http://fixture','/missing','fixture')
            kill.assert_called_once_with(1234,private_session.signal.SIGKILL)
            self.assertFalse(directory.exists())
        with tempfile.TemporaryDirectory() as foreign:
            read,write=os.pipe()
            try:self.assertEqual(private_session._cleanup(read,0,foreign,'u','r','b'),1)
            finally:os.close(read);os.close(write)
            self.assertTrue(Path(foreign).exists())

    def runtime_fixture(self):
        calls=[];fixture=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def reply(self,body):
                raw=json.dumps(body).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
            def do_GET(self):
                fixture.assertEqual(self.path,'/backends')
                self.reply({'local':{'location':'local','context':131072,'output':8192},'hosted':{'location':'hosted'}})
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));calls.append((self.path,body));self.reply(body)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        threading.Thread(target=server.serve_forever,kwargs={'poll_interval': 0.01},daemon=True).start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        return calls,'http://127.0.0.1:'+str(server.server_port)

    @pytest.mark.slow

    def test_launcher_uses_actual_local_backend_shape_and_binding_key_then_deletes(self):
        calls,url=self.runtime_fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'token').write_text('ROOT-CONTROL-FIXTURE')
            binary=root/'generated-opencode';receipt=root/'receipt.json'
            binary.write_text('''#!/usr/bin/python3
import json,os
from pathlib import Path
config=json.loads(Path(os.environ['OPENCODE_CONFIG']).read_text())
p=config['providers']['runtime-local'];key=p['settings']['apiKey']
assert key!='ROOT-CONTROL-FIXTURE' and len(key)==64
assert p['models']['default']['limit']['context']==131072
assert os.environ['OPENCODE_DB']==':memory:'
Path('''+repr(str(receipt))+''').write_text(json.dumps({'private_directory':str(Path(os.environ['OPENCODE_CONFIG']).parent),'key':key}))
''');binary.chmod(0o700)
            with mock.patch.object(private_session,'BINARY',binary), mock.patch.object(private_session,'configured_settings',return_value={}), mock.patch.object(private_session,'configured_cli',return_value={}):
                result=private_session.main(['--url',url,'--root',str(root),'run','Generated fixture'])
            self.assertEqual(result,0)
            info=json.loads(receipt.read_text());self.assertFalse(Path(info['private_directory']).exists())
            create=calls[0][1];self.assertEqual(create['driver'],'external');self.assertEqual(create['client_pid'],os.getpid())
            self.assertEqual(calls[-1][0],'/instances/'+create['id']+'/delete')
            import hashlib,hmac
            self.assertEqual(info['key'],hmac.new(b'ROOT-CONTROL-FIXTURE',create['id'].encode(),hashlib.sha256).hexdigest())

    @pytest.mark.slow
    def test_close_escalates_but_interrupt_preserves_the_private_session(self):
        calls,url=self.runtime_fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'token').write_text('GENERATED-ROOT')
            binary=root/'native-fixture'
            binary.write_text("#!/usr/bin/python3\nimport os,signal,time\nsignal.signal(signal.SIGTERM,signal.SIG_IGN)\nsignal.signal(signal.SIGINT,lambda *_:print('INTERRUPTED',flush=True))\nprint('READY',flush=True)\ntime.sleep(60)\n")
            binary.chmod(0o700)
            code="from pathlib import Path;from cointos_scheduler import private_session as p,processes;processes.STOP_GRACE_SECONDS=.03;p.BINARY=Path("+repr(str(binary))+");p.configured_settings=lambda:{};p.configured_cli=lambda:{};raise SystemExit(p.main("+repr(['--url',url,'--root',str(root),'run','Generated'])+"))"
            launcher=subprocess.Popen([sys.executable,'-c',code],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                self.assertEqual(launcher.stdout.readline().strip(),'READY')
                folder=Path(calls[-1][1]['station']['directory']);self.assertTrue(folder.exists())
                launcher.send_signal(signal.SIGINT)
                self.assertEqual(launcher.stdout.readline().strip(),'INTERRUPTED')
                self.assertIsNone(launcher.poll())
                start=time.monotonic();launcher.terminate();launcher.wait(timeout=2)
                self.assertLess(time.monotonic()-start,1)
                self.assertFalse(folder.exists())
                self.assertTrue(calls[-1][0].endswith('/delete'))
            finally:
                if launcher.poll() is None:launcher.kill();launcher.wait(timeout=1)
                launcher.stdout.close();launcher.stderr.close()
