import asyncio
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

import aiohttp
from aiohttp import web
from agent_events import runtime_feed
from agent_runtime import lifecycle_push, store


async def start_server(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f'http://127.0.0.1:{port}'


def commit_independent(root, owner, kind, data):
    """Commit directly via an independent SQLite WAL connection."""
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


class RuntimeFeedTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.root = store.initialize(Path(self.tmpdir.name) / 'runtime-state')
        self.service = {
            'root': self.root,
            'token': 'feed-bearer-secret',
            'config': {'poll_seconds': 999, 'heartbeat_seconds': 999},
            'closing': False,
        }
        self.requests_seen = []
        self.drop_after_first = False
        self.dropped_once = False

        self.app = web.Application()
        self.app['service'] = self.service

        async def route_events(request):
            self.requests_seen.append({
                'query': dict(request.query),
                'last_event_id': request.headers.get('Last-Event-ID'),
                'auth': request.headers.get('Authorization'),
            })
            if self.drop_after_first and not self.dropped_once:
                self.dropped_once = True
                # Serve only currently durable lifecycle events and drop the TCP stream.
                after = int(request.query.get('after', '0'))
                events = lifecycle_push.read_lifecycle_events(self.root, after=after)
                response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
                await response.prepare(request)
                for event in events:
                    await response.write(lifecycle_push.format_sse(event))
                await response.write_eof()
                return response
            return await lifecycle_push.stream_events(request, request.app['service'])

        async def cleanup(app):
            app['service']['closing'] = True
            lifecycle_push.close_watcher(app['service'])

        self.app.router.add_get('/events', route_events)
        self.app.on_shutdown.append(cleanup)
        self.runner, self.url = await start_server(self.app)
        self.addAsyncCleanup(self.runner.cleanup)

    async def test_prompt_wake_excludes_output_with_poll_seconds_999(self):
        stop = asyncio.Event()
        received = []

        async def consume():
            async for event in runtime_feed.iter_lifecycle_events(
                self.url,
                self.service['token'],
                after=0,
                reconnect_delay=0.05,
                stop_event=stop,
            ):
                received.append(event)
                stop.set()
                break

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.05)

        started = time.monotonic()
        await asyncio.to_thread(commit_independent, self.root, 'exec_1', 'output', {'text': 'SECRET_OUTPUT'})
        await asyncio.to_thread(commit_independent, self.root, 'exec_1', 'chunk', {'chunk': 'SECRET_CHUNK'})
        await asyncio.to_thread(commit_independent, self.root, 'exec_1', 'token', {'token': 'SECRET_TOKEN'})
        expected_seq = await asyncio.to_thread(
            commit_independent,
            self.root,
            'exec_1',
            'context.exhausted',
            {'transcript_available': True},
        )
        await asyncio.wait_for(task, timeout=2.0)
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 1.0, f'expected prompt inotify wake, took {elapsed:.3f}s')
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]['seq'], expected_seq)
        self.assertEqual(received[0]['kind'], 'context.exhausted')
        self.assertEqual(received[0]['owner'], 'exec_1')
        self.assertNotIn('SECRET_OUTPUT', json.dumps(received))
        self.assertNotIn('SECRET_CHUNK', json.dumps(received))
        self.assertNotIn('SECRET_TOKEN', json.dumps(received))

    async def test_caller_after_cursor_replays_durable_ledger(self):
        seq1 = commit_independent(self.root, 'exec_2', 'daemon.ready', {'pid': 1})
        commit_independent(self.root, 'exec_2', 'output', {'text': 'ignored'})
        seq2 = commit_independent(self.root, 'exec_2', 'request.complete', {'id': 'r2'})
        seq3 = commit_independent(self.root, 'exec_2', 'instance.stop', {'id': 'exec_2'})

        stop = asyncio.Event()
        got = []
        async for event in runtime_feed.iter_lifecycle_events(
            self.url,
            self.service['token'],
            after=seq1,
            stop_event=stop,
        ):
            got.append(event)
            if len(got) == 2:
                stop.set()
                break

        self.assertEqual([e['seq'] for e in got], [seq2, seq3])
        self.assertEqual([e['kind'] for e in got], ['request.complete', 'instance.stop'])
        self.assertEqual(self.requests_seen[0]['query']['after'], str(seq1))
        self.assertEqual(self.requests_seen[0]['last_event_id'], str(seq1))

    async def test_reconnect_preserves_id_and_replays_across_gaps(self):
        self.drop_after_first = True
        seq1 = commit_independent(self.root, 'exec_3', 'daemon.ready', {'pid': 7})

        stop = asyncio.Event()
        got = []

        async def consume():
            async for event in runtime_feed.iter_lifecycle_events(
                self.url,
                self.service['token'],
                after=0,
                reconnect_delay=0.05,
                max_reconnect_delay=0.1,
                stop_event=stop,
            ):
                got.append(event)
                if len(got) == 1:
                    # While client is reconnecting, commit non-lifecycle gap + new lifecycle events.
                    await asyncio.to_thread(commit_independent, self.root, 'exec_3', 'output', {'text': 'gap-output'})
                    await asyncio.to_thread(commit_independent, self.root, 'exec_3', 'request.interrupted', {'id': 'r3'})
                    await asyncio.to_thread(commit_independent, self.root, 'exec_3', 'daemon.died', {'pid': 7})
                elif len(got) == 3:
                    stop.set()
                    break

        await asyncio.wait_for(consume(), timeout=3.0)

        self.assertEqual([e['kind'] for e in got], ['daemon.ready', 'request.interrupted', 'daemon.died'])
        self.assertEqual(got[0]['seq'], seq1)
        self.assertGreater(got[1]['seq'], seq1 + 1)  # skipped output seq
        self.assertGreater(got[2]['seq'], got[1]['seq'])
        # Second HTTP request must carry after=seq1 and Last-Event-ID=seq1.
        self.assertGreaterEqual(len(self.requests_seen), 2)
        self.assertEqual(self.requests_seen[1]['query']['after'], str(seq1))
        self.assertEqual(self.requests_seen[1]['last_event_id'], str(seq1))

    async def test_unauthorized_raises_immediately(self):
        with self.assertRaises(aiohttp.ClientResponseError) as ctx:
            async for _ in runtime_feed.iter_lifecycle_events(
                self.url,
                'wrong-token',
                after=0,
                reconnect_delay=0.05,
            ):
                pass
        self.assertEqual(ctx.exception.status, 401)


if __name__ == '__main__':
    unittest.main()
