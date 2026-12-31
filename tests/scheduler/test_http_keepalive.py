"""Regression tests for HTTP keep-alive reuse and duplicate-info elimination."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import socket
import socketserver
import threading
import unittest

from cointos_scheduler import client, control_socket, native_http


class _CountingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, handler):
        self.accepted_connections = 0
        self.ops = []
        super().__init__(('127.0.0.1', 0), handler)

    def get_request(self):
        sock, addr = super().get_request()
        # Without NODELAY the split header/body response segments meet loopback
        # delayed ACKs and each round trip stalls ~40ms on Nagle.
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.accepted_connections += 1
        return sock, addr


class _KeepAliveHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, format, *args):
        pass

    def _reply(self, payload):
        raw = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Connection', 'keep-alive')
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.server.ops.append(('GET', self.path))
        self._reply({'ok': True, 'path': self.path})

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        body = json.loads(self.rfile.read(length).decode()) if length else {}
        op = body.get('op', self.path)
        self.server.ops.append(('POST', op))
        if op == 'info':
            self._reply({'result': {'epoch': 'ep1', 'experimental_cache_switch': True,
                                    'resident_state_bytes': 1024, 'owners': ['ns:a'], 'context': 1024}})
        else:
            self._reply({'result': {'ok': True}})


class HttpKeepAliveTests(unittest.TestCase):
    def setUp(self):
        self.server = _CountingHTTPServer(_KeepAliveHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_scheduler_client_reuses_one_tcp_connection(self):
        for _ in range(10):
            res = client.call(self.url, 'tok', 'health')
            self.assertTrue(res['ok'])
        self.assertEqual(len(self.server.ops), 10)
        self.assertEqual(self.server.accepted_connections, 1)

    def test_native_http_reuses_one_tcp_connection(self):
        cfg = {'url': self.url, 'timeout': 5}
        for _ in range(10):
            res = native_http.call(cfg, 'info')
            self.assertEqual(res['identity'], 'ep1')
        self.assertEqual(len(self.server.ops), 10)
        self.assertEqual(self.server.accepted_connections, 1)


if __name__ == '__main__':
    unittest.main()
