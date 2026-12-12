"""The production step scheduler talks directly to a generated native HTTP engine."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import tempfile
import threading
import unittest
from cointos_scheduler import control_socket


class NativeHttp(unittest.TestCase):
    def test_prompt_pin_survives_tail_change_and_cache_loss_recovers(self):
        owners={};active=None;prefills=[];lost=[False];released=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                nonlocal active
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.path=='/tokenize':result={'tokens':list(body['content'].encode())}
                elif self.path=='/detokenize':result={'content':bytes(body['tokens']).decode()}
                else:
                    op=body['op']
                    if op=='info':result={'epoch':'generated','experimental_cache_switch':True,'prompt_guard':True,'owners':list(owners),'resident_state_bytes':1}
                    elif op=='render':
                        text=''.join('<|im_start|>'+m['role']+'\n'+m.get('content','')+'<|im_end|>\n' for m in body['messages'])+'<|im_start|>assistant\nWXYZ'
                        result={'prompt':text,'tokens':list(text.encode())}
                    elif op=='select':
                        active=body['owner'];row=owners.setdefault(active,{'tokens':[],'prompt':[]});wanted=body.get('tokens')
                        candidates=[row['tokens'],row['prompt']]
                        result={'tokens':row['tokens'] if wanted is None else max((x for x in candidates if wanted[:len(x)]==x),key=len,default=[])}
                    elif op=='release_residents':
                        for owner in body['owners']:owners.pop(owner,None);released.append(owner)
                        result={}
                    elif op in ('prefill','think'):
                        if lost[0]:
                            lost[0]=False;self.send({'error':'lost: generated cache eviction'});return
                        row=owners[active];tokens=body['tokens'];new=[] if op=='prefill' else [111,107]
                        if op=='prefill':
                            if body.get('keep_prefix',True):row['prompt']=tokens
                            prefills.append((len(tokens),body['held']))
                        row['tokens']=tokens+new
                        result={'tokens':new,'held':len(row['tokens']),'done':op=='think','prefill_tokens':len(tokens)-body['held'],
                            'cache_tokens':body['held'],'generation_seconds':.02,'prefill_seconds':.01}
                    else:raise AssertionError(op)
                    result={'result':result}
                self.send(result)
            def send(self,value):
                raw=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,kwargs={'poll_interval':0.01},daemon=True).start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as temp:
            cfg={'url':'http://127.0.0.1:'+str(server.server_port),'model':'generated','namespace':'test','prefix_selection':True,
                 'read_chunk_tokens':64,'chunk_tokens':128,'cache_directory':temp}
            body={'messages':[{'role':'user','content':'Generated task'}],'stream':True};state=None
            for _ in range(20):
                result=control_socket.step(cfg,'one',body,state);state=result['state']
                if result['done']:break
            self.assertTrue(result['done']);self.assertIn('"content": "ok"',''.join(result['chunks']))
            prompt=len(state['prompt']);prefills.clear()
            # A different rendering of the completed tail must retain the old prompt pin.
            follow={**body,'messages':[*body['messages'],{'role':'assistant','content':'OK'},{'role':'user','content':'Follow up'}]}
            result=control_socket.step(cfg,'one',follow,None)
            self.assertGreaterEqual(prefills[0][1],prompt-32);self.assertEqual(released,[])
            # Initial prefill batches harder than steady-state reads.
            self.assertLessEqual(prefills[0][0]-prefills[0][1],max(cfg['read_chunk_tokens']*4,4096))
            lost[0]=True
            reset=control_socket.step(cfg,'one',follow,result['state'])
            self.assertTrue(reset['cache_reset']);self.assertEqual(reset['state']['prompt'],result['state']['prompt'])
            self.assertEqual(released,['test:one'])
            for _ in range(20):
                reset=control_socket.step(cfg,'one',follow,reset['state'])
                if reset['done']:break
            self.assertTrue(reset['done'])

    def test_diverged_prompt_with_prefix_selection_releases_stale_resident_before_cold_prefill(self):
        owners={};active=None;released=[];prompt_at_first_prefill=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                nonlocal active
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.path=='/tokenize':result={'tokens':list(body['content'].encode())}
                elif self.path=='/detokenize':result={'content':bytes(body['tokens']).decode()}
                else:
                    op=body['op']
                    if op=='info':result={'epoch':'generated','experimental_cache_switch':True,'prompt_guard':True,'owners':list(owners),'resident_state_bytes':1}
                    elif op=='render':
                        text=''.join('<|im_start|>'+m['role']+'\n'+m.get('content','')+'<|im_end|>\n' for m in body['messages'])+'<|im_start|>assistant\nWXYZ'
                        result={'prompt':text,'tokens':list(text.encode())}
                    elif op=='select':
                        # Emulate an un-restarted frontend that returns [] on mismatch without auto-releasing.
                        active=body['owner'];row=owners.setdefault(active,{'tokens':[],'prompt':[]});wanted=body.get('tokens')
                        candidates=[row['tokens'],row['prompt']]
                        result={'tokens':row['tokens'] if wanted is None else max((x for x in candidates if wanted[:len(x)]==x),key=len,default=[])}
                    elif op=='release_residents':
                        for owner in body['owners']:owners.pop(owner,None);released.append(owner)
                        result={}
                    elif op in ('prefill','think'):
                        row=owners[active];tokens=body['tokens'];new=[] if op=='prefill' else [111,107]
                        if op=='prefill':
                            if not prompt_at_first_prefill and body['held']==0:
                                prompt_at_first_prefill.append(list(row['prompt']))
                            if body.get('keep_prefix',True):row['prompt']=tokens
                        row['tokens']=tokens+new
                        result={'tokens':new,'held':len(row['tokens']),'done':op=='think','prefill_tokens':len(tokens)-body['held'],
                            'cache_tokens':body['held'],'generation_seconds':.02,'prefill_seconds':.01}
                    else:raise AssertionError(op)
                    result={'result':result}
                self.send(result)
            def send(self,value):
                raw=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,kwargs={'poll_interval':0.01},daemon=True).start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as temp:
            cfg={'url':'http://127.0.0.1:'+str(server.server_port),'model':'generated','namespace':'test','prefix_selection':True,
                 'read_chunk_tokens':32,'initial_prefill_chunk_tokens':32,'chunk_tokens':128,'cache_directory':temp}
            first={'messages':[{'role':'user','content':'Initial long context '*20}],'stream':True};state=None
            for _ in range(40):
                result=control_socket.step(cfg,'one',first,state);state=result['state']
                if result['done']:break
            self.assertTrue(result['done'])
            self.assertGreater(len(owners['test:one']['prompt']),300)
            released.clear();prompt_at_first_prefill.clear()
            # Compacted prompt diverges from old prompt; first prefill chunk stops before prompt_guard.
            compacted={'messages':[{'role':'user','content':'Compacted fresh summary '*6}],'stream':True}
            step1=control_socket.step(cfg,'one',compacted,None)
            self.assertFalse(step1['done'])
            self.assertEqual(released,['test:one'])
            self.assertEqual(prompt_at_first_prefill,[[]])
            self.assertEqual(owners['test:one']['prompt'],[])

    def test_json_think_records_wall_timing_and_observes_throughput_without_prefill_or_double_count(self):
        import base64
        from unittest.mock import patch
        from cointos_scheduler import native_http, throughput

        mode = {'response': 'json_no_timing'}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                op = body['op']
                if op == 'prefill':
                    raw = json.dumps({'result': {'held': 10, 'prefill_tokens': 10, 'prefill_seconds': 0.02}}).encode()
                    self.send_response(200); self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
                    return
                if mode['response'] == 'ndjson':
                    lines = [
                        json.dumps({'stream': {'tokens': [1, 2], 'pieces': base64.b64encode(b'ab').decode()}}) + '\n',
                        json.dumps({'stream': {'tokens': [3], 'pieces': base64.b64encode(b'c').decode()}}) + '\n',
                        json.dumps({'result': {'tokens': [1, 2, 3], 'held': 13, 'done': True, 'generation_seconds': 0.05}}) + '\n',
                    ]
                    raw = ''.join(lines).encode()
                    self.send_response(200); self.send_header('Content-Type', 'application/x-ndjson')
                    self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
                    return
                res = {'tokens': [10, 11, 12, 13], 'held': 14, 'done': False}
                if mode['response'] == 'json_with_timing':
                    res['generation_seconds'] = 0.25
                raw = json.dumps({'result': res}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        cfg = {'url': 'http://127.0.0.1:' + str(server.server_port)}

        observed = []
        with patch.object(throughput, 'observe', side_effect=lambda n: observed.append(n)):
            # 1. Prefill must never observe decode throughput or synthesize generation_seconds.
            pre = native_http.call(cfg, 'prefill', tokens=[1]*10, held=0)
            self.assertNotIn('generation_seconds', pre)
            self.assertEqual(observed, [])

            # 2. JSON think without generation_seconds gets wall-clock timing & observes once.
            mode['response'] = 'json_no_timing'
            r1 = native_http.call(cfg, 'think', tokens=[1]*10, held=10, max_new=4)
            self.assertGreater(r1.get('generation_seconds', 0), 0)
            self.assertEqual(observed, [4])

            # 3. JSON think with explicit backend generation_seconds preserves it & observes once.
            mode['response'] = 'json_with_timing'
            r2 = native_http.call(cfg, 'think', tokens=[1]*10, held=10, max_new=4)
            self.assertEqual(r2['generation_seconds'], 0.25)
            self.assertEqual(observed, [4, 4])

            # 4. NDJSON think observes via frames only (no double-count on terminal receipt).
            mode['response'] = 'ndjson'
            r3 = native_http.call(cfg, 'think', tokens=[1]*10, held=10, max_new=3)
            self.assertEqual(r3['generation_seconds'], 0.05)
            self.assertEqual(observed, [4, 4, 2, 1])

    def test_missing_mtp_draft_state_triggers_cache_lost_release_and_recovery(self):
        from cointos_scheduler import native_http
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if body['op'] == 'think':
                    raw = json.dumps({'error': 'qwen4_serve: native MTP requires resident draft state; bind a draft image or attach_draft on a fresh sequence'}).encode()
                else:
                    raw = json.dumps({'result': {}}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        cfg = {'url': 'http://127.0.0.1:' + str(server.server_port)}
        with self.assertRaises(native_http.CacheLost):
            native_http.call(cfg, 'think', tokens=[1, 2], held=2, max_new=4)

    def test_dead_bridge_stdin_unavailable_raises_retryable_connection_error(self):
        from cointos_scheduler import native_http
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                _ = self.rfile.read(int(self.headers['Content-Length']))
                raw = json.dumps({'error': 'qwen4_serve stdin is unavailable: rewound resident ...'}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        cfg = {'url': 'http://127.0.0.1:' + str(server.server_port)}
        with self.assertRaises(ConnectionError):
            native_http.call(cfg, 'info')

    def test_ndjson_think_streams_live_sse_deltas_before_slice_finishes(self):
        import asyncio
        import base64
        from cointos_scheduler import model

        # Split an emoji (4-byte UTF-8) across two frames to verify incremental UTF-8 decoding.
        emoji_bytes = '🚀'.encode('utf-8')
        frames = [
            ([10], b'Hello'),
            ([11], b' world '),
            ([12], emoji_bytes[:2]),
            ([13], emoji_bytes[2:]),
        ]
        full_text = 'Hello world 🚀'
        frame1_seen = threading.Event()
        release_rest = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.path == '/tokenize':
                    raw = json.dumps({'tokens': [1, 2]}).encode()
                elif self.path == '/detokenize':
                    raw = json.dumps({'content': full_text}).encode()
                else:
                    op = body['op']
                    if op == 'info':
                        raw = json.dumps({'result': {'epoch': 'eng:test', 'experimental_cache_switch': True, 'context': 4096}}).encode()
                    elif op == 'render':
                        raw = json.dumps({'result': {'tokens': [1, 2, 3], 'prompt': 'hi'}}).encode()
                    elif op == 'select':
                        raw = json.dumps({'result': {'tokens': [1, 2, 3]}}).encode()
                    elif op == 'think':
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/x-ndjson')
                        self.send_header('Connection', 'close')
                        self.end_headers()
                        self.close_connection = True
                        toks0, bytes0 = frames[0]
                        self.wfile.write((json.dumps({'stream': {'tokens': toks0, 'pieces': base64.b64encode(bytes0).decode()}}) + '\n').encode())
                        self.wfile.flush()
                        release_rest.wait(timeout=2.0)
                        for toks, piece in frames[1:]:
                            self.wfile.write((json.dumps({'stream': {'tokens': toks, 'pieces': base64.b64encode(piece).decode()}}) + '\n').encode())
                            self.wfile.flush()
                        self.wfile.write((json.dumps({'result': {'tokens': [10, 11, 12, 13], 'held': 7, 'done': True}}) + '\n').encode())
                        self.wfile.flush()
                        return
                    else:
                        raw = json.dumps({'result': {}}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)

        backend = {
            'adapter': 'cointos_scheduler.control_socket',
            'url': 'http://127.0.0.1:' + str(server.server_port),
            'model': 'qwen4-test',
            'namespace': 'test-ns',
            'chunk_tokens': 32,
        }
        emitted = []

        async def _emit(chunk: bytes):
            emitted.append(chunk.decode())
            if not frame1_seen.is_set() and 'Hello' in chunk.decode():
                frame1_seen.set()
                release_rest.set()

        result = asyncio.run(model.step(
            backend, 'owner1',
            {'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
            None, _emit,
        ))
        self.assertTrue(result['done'])
        # First frame MUST have been emitted BEFORE the remaining frames were released!
        self.assertTrue(frame1_seen.is_set())
        deltas = []
        for raw in emitted:
            if raw.startswith('data: ') and not raw.startswith('data: [DONE]'):
                obj = json.loads(raw[6:])
                c = obj['choices'][0]['delta'].get('content')
                if c:
                    deltas.append(c)
        self.assertGreaterEqual(len(deltas), 3)
        self.assertEqual(''.join(deltas), full_text)
