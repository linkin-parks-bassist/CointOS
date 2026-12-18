"""Provider-safe native tool results replace non-image file attachments with text."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest
import pytest


ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / 'cointos_scheduler/native_context_plugin/index.mjs'


@unittest.skipUnless(shutil.which('node'), 'Node required for plugin contract test')
class NativeContextFileParts(unittest.TestCase):
    def test_completed_non_image_file_parts_become_visible_text_notes(self):
        result = subprocess.run([
            'node', '--experimental-vm-modules',
            str(Path(__file__).parent / 'fixtures/native_context_file_parts.mjs'),
            str(PLUGIN),
        ], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('native context file-part regression passed', result.stdout)


@pytest.mark.slow
def test_real_native_read_pdf_keeps_file_bytes_out_of_followup_request(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from cointos_scheduler import worker

    native = Path.home() / '.opencode/bin/opencode'
    if not native.is_file():
        pytest.skip('stock OpenCode unavailable')

    payloads = []
    pdf = tmp_path / 'sample.pdf'
    pdf.write_bytes(b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n')

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            payloads.append(body)
            tool_result = any(m.get('role') == 'tool' for m in body['messages'])
            if tool_result:
                delta = {'role': 'assistant', 'content': 'Fixture complete.'}
                reason = 'stop'
            else:
                delta = {'role': 'assistant', 'tool_calls': [{
                    'index': 0, 'id': 'generated_read', 'type': 'function',
                    'function': {'name': 'read', 'arguments': json.dumps({'path': str(pdf)})},
                }]}
                reason = 'tool_calls'
            chunk = {'id': 'generated', 'object': 'chat.completion.chunk', 'created': 1,
                     'model': 'default', 'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]}
            end = {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': reason}]}
            raw = ('data: ' + json.dumps(chunk) + '\n\ndata: ' + json.dumps(end) +
                   '\n\ndata: [DONE]\n\n').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    threading.Thread(target=provider.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
    try:
        backend = {
            'mode': 'opencode', 'provider': 'generated', 'model': 'default',
            'provider_config': {
                'package': '@opencode/ai/providers/openai-compatible',
                'settings': {'baseURL': f'http://127.0.0.1:{provider.server_port}/v1',
                             'apiKey': 'generated-key'},
                'models': {'default': {'limit': {'context': 32768, 'output': 1024}}},
            },
        }
        instance = {'id': 'fixture', 'backend': 'fixture', 'lifetime': 'job',
                    'station': {'directory': str(tmp_path), 'tools': ['read']}}
        config = {'backends': {'fixture': backend}, 'opencode_binary': str(native)}
        worker.prepare_native_context(tmp_path, {'context': {
            'version': 1, 'instructions': 'Generated file-part fixture.'}}, backend)
        process, url, _ = worker.launch(tmp_path, instance, config, 'http://127.0.0.1:1', 'generated')
        password = (tmp_path / 'password').read_text()
        try:
            session = worker.native(url, password, 'session', {
                'title': 'Generated file-part fixture',
                'location': {'directory': str(tmp_path)}, 'agent': 'build'})['data']['id']
            worker.native(url, password, f'session/{session}/prompt',
                          {'text': 'Read sample.pdf, then finish.', 'resume': True})
            worker.native(url, password, f'experimental/session/{session}/wait', {})
            assert len(payloads) >= 2, payloads
            followup = json.dumps(payloads[-1])
            assert 'pdftotext' in followup, followup[:2000]
            assert 'JVBERi0' not in followup
            assert 'File attachment omitted from tool output' in followup
        finally:
            process.terminate()
            process.wait(timeout=10)
    finally:
        provider.shutdown()
        provider.server_close()
