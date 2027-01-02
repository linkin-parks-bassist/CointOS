import asyncio
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from aiohttp import ClientSession, web
from cointos_scheduler import lifecycle_push, store


async def start_server(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f'http://127.0.0.1:{port}'


def commit_independent(root, owner, kind, data):
    """Commit an event via an independent SQLite WAL connection (simulating a worker process)."""
    db = sqlite3.connect(Path(root) / 'state.sqlite3', timeout=30)
    try:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=FULL')
        db.execute('BEGIN IMMEDIATE')
        seq = store.emit(db, owner, kind, data)
        db.commit()
        return seq
    finally:
        db.close()


async def read_sse_frame(content):
    """Read a single SSE data frame as (id_str, parsed_json)."""
    event_id = None
    data_lines = []
    while True:
        raw = await content.readline()
        if not raw:
            return None
        line = raw.decode('utf-8').rstrip('\r\n')
        if line == '':
            if data_lines:
                return event_id, json.loads('\n'.join(data_lines))
            event_id = None
            continue
        if line.startswith(':'):
            continue
        field, _sep, value = line.partition(':')
        if value.startswith(' '):
            value = value[1:]
        if field == 'id':
            event_id = value
        elif field == 'data':
            data_lines.append(value)


class LifecyclePushTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.root = store.initialize(Path(self.tmpdir.name) / 'state')
        self.service = {
            'root': self.root,
            'token': 'test-bearer-token',
            'config': {'poll_seconds': 999, 'heartbeat_seconds': 999},
            'closing': False,
        }
        self.app = web.Application()
        self.app['service'] = self.service

        async def route_events(request):
            try:
                return await lifecycle_push.stream_events(request, request.app['service'])
            except (ValueError, KeyError, TypeError) as error:
                return web.json_response({'error': str(error)}, status=400)

        async def cleanup(app):
            app['service']['closing'] = True
            lifecycle_push.close_watcher(app['service'])

        self.app.router.add_get('/events', route_events)
        self.app.on_shutdown.append(cleanup)
        self.runner, self.url = await start_server(self.app)
        self.addAsyncCleanup(self.runner.cleanup)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.headers = {'Authorization': 'Bearer ' + self.service['token']}

    async def test_independent_db_commit_wakes_promptly_with_poll_seconds_999(self):
        async with self.http.get(
            f'{self.url}/events?follow=1&channel=lifecycle&after=0',
            headers=self.headers,
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get('Content-Type'), 'text/event-stream')
            # Give the server loop a tick to subscribe and enter dirty.wait().
            await asyncio.sleep(0.05)

            started = time.monotonic()
            expected_seq = await asyncio.to_thread(
                commit_independent,
                self.root,
                'run_1',
                'request.complete',
                {'id': 'req_1'},
            )
            frame = await asyncio.wait_for(read_sse_frame(resp.content), timeout=2.0)
            elapsed = time.monotonic() - started

            self.assertIsNotNone(frame)
            event_id, payload = frame
            self.assertLess(elapsed, 1.0, f'expected immediate inotify wake, took {elapsed:.3f}s')
            self.assertEqual(event_id, str(expected_seq))
            self.assertEqual(payload['seq'], expected_seq)
            self.assertEqual(payload['owner'], 'run_1')
            self.assertEqual(payload['kind'], 'request.complete')
            self.assertEqual(payload['data'], {'id': 'req_1'})
            self.assertIsInstance(payload['at'], float)

    async def test_excludes_output_token_chunk_and_includes_explicit_lifecycle_kinds(self):
        excluded = [
            ('output', {'text': 'SECRET_OUTPUT_CONTENT'}),
            ('chunk', {'chunk': 'SECRET_CHUNK_CONTENT'}),
            ('token', {'token': 'SECRET_TOKEN_CONTENT'}),
        ]
        included = sorted(lifecycle_push.LIFECYCLE_KINDS)
        expected_kinds = {
            'native.turn.complete',
            'native.error', 'inference.error', 'inference.failed', 'inference.stalled', 'inference.stall_abort',
            'request.failed', 'instance.configuration_error', 'instance.configuration_refresh',
            'instance.configuration_restored',
            'credential.renewal_needed', 'credential.retry', 'backend.fallback',
            'request.accepted', 'request.running', 'session.rotated', 'instance.backend',
            'request.complete',
            'request.interrupted',
            'request.requeued',
            'request.cancelled',
            'request.exhausted',
            'instance.pause',
            'instance.resume',
            'instance.stop',
            'instance.delete',
            'instance.complete',
            'instance.wait',
            'instance.configuration',
            'daemon.failed', 'daemon.crash_loop',
            'daemon.died',
            'daemon.ready',
            'context.exhausted',
        }
        self.assertEqual(lifecycle_push.LIFECYCLE_KINDS, expected_kinds)

        for kind, data in excluded:
            commit_independent(self.root, 'run_2', kind, data)
        for kind in included:
            commit_independent(self.root, 'run_2', kind, {'kind': kind})
        for kind, data in excluded:
            commit_independent(self.root, 'run_2', kind, data)

        received = []
        async with self.http.get(
            f'{self.url}/events?follow=1&channel=lifecycle&after=0',
            headers=self.headers,
        ) as resp:
            self.assertEqual(resp.status, 200)
            for _ in included:
                event_id, payload = await asyncio.wait_for(read_sse_frame(resp.content), timeout=2.0)
                self.assertEqual(event_id, str(payload['seq']))
                received.append(payload)

            # Inspect the committed frontier instead of waiting an arbitrary
            # interval to infer that no excluded event exists.
            records = lifecycle_push.read_lifecycle_events(self.root)
            self.assertEqual([item['kind'] for item in records], included)

        self.assertEqual([item['kind'] for item in received], included)
        serialized = json.dumps(received)
        self.assertNotIn('SECRET_OUTPUT_CONTENT', serialized)
        self.assertNotIn('SECRET_CHUNK_CONTENT', serialized)
        self.assertNotIn('SECRET_TOKEN_CONTENT', serialized)

    async def test_after_and_last_event_id_replay(self):
        seq1 = commit_independent(self.root, 'run_3', 'daemon.ready', {'pid': 101})
        commit_independent(self.root, 'run_3', 'output', {'output': 'ignored'})
        seq2 = commit_independent(self.root, 'run_3', 'request.complete', {'id': 'req_a'})
        seq3 = commit_independent(self.root, 'run_3', 'context.exhausted', {'reason': 'limit'})

        async with self.http.get(
            f'{self.url}/events?follow=1&channel=lifecycle&after={seq1}',
            headers=self.headers,
        ) as resp:
            self.assertEqual(resp.status, 200)
            _, first = await asyncio.wait_for(read_sse_frame(resp.content), timeout=2.0)
            _, second = await asyncio.wait_for(read_sse_frame(resp.content), timeout=2.0)
            self.assertEqual([first['seq'], second['seq']], [seq2, seq3])

        async with self.http.get(
            f'{self.url}/events?follow=1&channel=lifecycle',
            headers={**self.headers, 'Last-Event-ID': str(seq2)},
        ) as resp:
            self.assertEqual(resp.status, 200)
            _, only = await asyncio.wait_for(read_sse_frame(resp.content), timeout=2.0)
            self.assertEqual(only['seq'], seq3)

    async def test_coalescing_burst_delivers_all_in_order_without_duplicates(self):
        async with self.http.get(
            f'{self.url}/events?follow=1&channel=lifecycle&after=0',
            headers=self.headers,
        ) as resp:
            await asyncio.sleep(0.05)

            def burst():
                seqs = []
                for idx in range(10):
                    commit_independent(self.root, 'run_4', 'output', {'n': idx})
                    seqs.append(commit_independent(self.root, 'run_4', 'request.complete', {'n': idx}))
                return seqs

            expected = await asyncio.to_thread(burst)
            got = []
            for _ in expected:
                _, payload = await asyncio.wait_for(read_sse_frame(resp.content), timeout=2.0)
                got.append(payload['seq'])
            self.assertEqual(got, expected)

    async def test_auth_and_query_validation(self):
        async with self.http.get(f'{self.url}/events?follow=1&channel=lifecycle&after=0') as resp:
            self.assertEqual(resp.status, 401)
        async with self.http.get(
            f'{self.url}/events?follow=1&channel=output&after=0',
            headers=self.headers,
        ) as resp:
            self.assertEqual(resp.status, 400)


if __name__ == '__main__':
    unittest.main()
