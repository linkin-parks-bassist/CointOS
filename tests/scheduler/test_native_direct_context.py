"""Verify direct-provider startup reaches the actual native provider request."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
import pytest
from cointos.spawning import job_guidance
from cointos import knowledge, service
from cointos_scheduler import worker

pytestmark = pytest.mark.slow
NATIVE = Path.home() / '.opencode/bin/opencode'


@unittest.skipUnless(NATIVE.is_file(), 'native OpenCode unavailable')
class DirectContextTest(unittest.TestCase):
    def test_prepared_identity_is_in_first_and_followup_provider_context(self):
        payloads = []
        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                payloads.append(body)
                chunk = {'id': 'generated', 'object': 'chat.completion.chunk', 'created': 1,
                         'model': 'default', 'choices': [{'index': 0, 'delta': {
                             'role': 'assistant', 'content': 'Fixture complete.'}, 'finish_reason': None}]}
                end = {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}
                raw = ('data: '+json.dumps(chunk)+'\n\ndata: '+json.dumps(end)+'\n\ndata: [DONE]\n\n').encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
        threading.Thread(target=provider.serve_forever, kwargs={'poll_interval': .01}, daemon=True).start()
        self.addCleanup(provider.server_close)
        self.addCleanup(provider.shutdown)
        with tempfile.TemporaryDirectory(prefix='native-direct-context-') as temp:
            root = Path(temp)
            project=root/'station'; project.mkdir()
            personal=root/'child'; personal.mkdir()
            global_tree=root/'global';global_tree.mkdir()
            marker='Generated station policy from a designated leaf.'
            owner=root/'owner';owner.mkdir()
            owner_marker='Generated persistent owner inline.'
            knowledge.run(owner,'init','Generated owner orientation.\n\n![[how/to/check.md]]',global_tree=global_tree)
            knowledge.run(owner,'add','--local','--','how to check',owner_marker,global_tree=global_tree)
            # The released owner registry must recognize the same actor as the child binding.
            knowledge.environment(owner, global_tree, actor='fixture-parent')
            knowledge.run(project,'init','![[how/to/review.md]]',global_tree=global_tree)
            knowledge.run(project,'add','--local','--','how to review',marker,global_tree=global_tree)
            binding=service.station_binding({'config':{'global_tree':str(global_tree)},'url':'http://fixture','token':'generated'},
                {'directory':str(project),'tools':[]},'fixture',personal/'.knowledge',lineage=['fixture-parent'])
            del binding['mcp']['cointos']  # The generated provider needs no controller.
            binding['released_owner_orientation']=str(owner)
            registry=Path(binding['mcp']['knowledgetrees']['environment']['KT_CONFIG'])
            self.assertNotIn('parent',json.loads(registry.read_text())['roots'])
            instance = {'id': 'fixture', 'backend': 'fixture', 'lifetime':'job', 'station':binding}
            backend = {'mode': 'opencode', 'provider': 'generated', 'model': 'default', 'provider_config': {
                'package': '@opencode/ai/providers/openai-compatible',
                'settings': {'baseURL': f'http://127.0.0.1:{provider.server_port}/v1', 'apiKey': 'generated-key'},
                'models': {'default': {'limit': {'context': 32768, 'output': 1024}}}}}
            config = {'backends': {'fixture': backend}, 'opencode_binary': str(NATIVE)}
            instructions = 'You are fixture-identity. Startup orientation: fixture-project.' + job_guidance('fixture-parent')
            worker.prepare_native_context(root, {'context': {'version': 1, 'instructions': instructions}}, backend)
            process, url, _ = worker.launch(root, instance, config, 'http://127.0.0.1:1', 'generated')
            self.addCleanup(lambda: process.poll() is None and process.terminate())
            password = (root/'password').read_text()
            try:
                session = worker.native(url, password, 'session', {'title': 'Generated direct fixture',
                    'location': {'directory': str(project)}, 'agent': 'build'})['data']['id']
                for text in ['First fixture turn.', 'Followup fixture turn.']:
                    worker.prepare_native_context(root, {'text': text}, backend)
                    worker.native(url, password, f'session/{session}/prompt', {'text': text, 'resume': True})
                    worker.native(url, password, f'experimental/session/{session}/wait', {})
                self.assertEqual(len(payloads), 2)
                for payload in payloads:
                    text = '\n'.join(str(m.get('content', '')) for m in payload['messages']
                                     if m['role'] in ('system', 'developer'))
                    self.assertEqual(text.count(instructions), 1)
                    self.assertEqual(text.count(marker), 1)
                    self.assertEqual(text.count(owner_marker), 1)
                    self.assertIn('return await tools.cointos.complete_job(', text)
                    self.assertIn(worker.NATIVE_HARNESS.strip(), text)
            finally:
                process.terminate()
                process.wait(timeout=10)
