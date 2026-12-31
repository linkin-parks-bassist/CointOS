"""Prompt durable daemon.died via kernel pidfd with poll_seconds=999."""
import pytest
import asyncio
import contextlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from aiohttp import ClientSession, web
from cointos_scheduler import processes, service, store
from tests.scheduler.test_injection_boundaries import chunk
from tests.scheduler.test_lifecycle_push import read_sse_frame
from tests.scheduler.test_runtime import start

pytestmark = pytest.mark.slow


def _proc_started(pid):
    try:
        parts = Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()
        return parts[19]
    except (OSError, IndexError):
        return f'generated-start-{pid}'


def _kill_if_alive(pid):
    if not pid:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


class PidfdLifecycleTest(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(hasattr(os, 'pidfd_open'), 'os.pidfd_open unavailable')
    async def test_pidfd_watch_worker_reconciles_killed_subprocess_promptly_with_poll_seconds_999(self):
        with tempfile.TemporaryDirectory(prefix='generated-pidfd-subproc-') as temporary:
            root = Path(temporary)
            work = root / 'work'
            work.mkdir()
            config = {
                'poll_seconds': 999,
                'heartbeat_seconds': 999,
                'backends': {
                    'fixture': {
                        'mode': 'request',
                        'location': 'hosted',
                        'url': 'http://127.0.0.1:9/v1',
                        'model': 'fixture',
                        'context': 32768,
                        'output': 1024,
                    }
                },
            }
            app = service.application(root / 'state', config, 'http://generated')
            runner, url = await start(app)
            app['service']['url'] = url
            store.atomic_json(root / 'state/controller.json', {'url': url, 'config': app['service']['config']})
            http = ClientSession()
            proc = None
            ident = 'pidfd-subproc'
            try:
                child_log = (root / 'child.log').open('wb')
                try:
                    proc = subprocess.Popen(
                        [sys.executable, '-c', 'import time; time.sleep(60)'],
                        start_new_session=True,
                        stdout=child_log,
                        stderr=child_log,
                    )
                finally:
                    child_log.close()

                started = _proc_started(proc.pid)
                instance = {
                    'id': ident,
                    'backend': 'fixture',
                    'backend_signature': service.backend_signature(config['backends']['fixture']),
                    'station': {'directory': str(work), 'tools': [], 'mcp': {}},
                    'lifetime': 'persistent',
                    'state': 'idle',
                    'session': 'ses_pidfd_fixture',
                    'pid': proc.pid,
                    'process_started': started,
                    'created_at': time.time(),
                }
                with store.transaction(root / 'state') as db:
                    store.put(db, 'instances', ident, instance)
                    store.emit(db, ident, 'daemon.ready', {'pid': proc.pid, 'session': instance['session']})
                app['service']['children'][ident] = proc
                service.ensure_worker(app['service'], instance)
                self.assertEqual(app['service']['worker_watchers'][ident][0], proc.pid)

                headers = {'Authorization': 'Bearer ' + app['service']['token']}
                async with http.get(
                    f'{url}/events?follow=1&channel=lifecycle&after=0',
                    headers=headers,
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    _, ready_frame = await asyncio.wait_for(read_sse_frame(resp.content), timeout=2.0)
                    self.assertEqual(ready_frame['kind'], 'daemon.ready')

                    killed_at = time.monotonic()
                    os.kill(proc.pid, signal.SIGKILL)

                    died_frame = None
                    deadline = killed_at + 2.0
                    while time.monotonic() < deadline:
                        _, frame = await asyncio.wait_for(
                            read_sse_frame(resp.content),
                            timeout=max(0.05, deadline - time.monotonic()),
                        )
                        if frame['owner'] == ident and frame['kind'] == 'daemon.died':
                            died_frame = frame
                            break
                    elapsed = time.monotonic() - killed_at

                self.assertIsNotNone(died_frame, 'expected daemon.died lifecycle SSE event')
                self.assertLess(elapsed, 1.0, f'expected prompt pidfd wake <1s, took {elapsed:.3f}s')
                self.assertEqual(died_frame['data']['pid'], proc.pid)
                self.assertEqual(died_frame['data']['session'], 'ses_pidfd_fixture')

                with contextlib.closing(store.connect(root / 'state')) as db:
                    died_events = [
                        e for e in store.events(db, ident)
                        if e['kind'] == 'daemon.died' and e['data'].get('pid') == proc.pid
                    ]
                self.assertEqual(len(died_events), 1)
            finally:
                if proc is not None:
                    _kill_if_alive(proc.pid)
                    with contextlib.suppress(Exception):
                        proc.wait(timeout=2)
                with contextlib.suppress(Exception):
                    await service.control(app['service'], ident, 'delete')
                await http.close()
                await runner.cleanup()

    @unittest.skipUnless(
        hasattr(os, 'pidfd_open') and (Path.home() / '.opencode/bin/opencode').is_file(),
        'native OpenCode or os.pidfd_open unavailable',
    )
    async def test_native_worker_kill_emits_daemon_died_promptly_via_pidfd(self):
        with tempfile.TemporaryDirectory(prefix='generated-pidfd-native-') as temporary:
            root = Path(temporary)
            work = root / 'work'
            work.mkdir()

            async def upstream(request):
                await request.json()
                body = (
                    chunk({'role': 'assistant', 'content': 'Generated pidfd fixture response.'})
                    + chunk(finish='stop')
                    + b'data: [DONE]\n\n'
                )
                return web.Response(body=body, content_type='text/event-stream')

            provider = web.Application()
            provider.router.add_post('/v1/chat/completions', upstream)
            provider_runner, provider_url = await start(provider)

            config = {
                'poll_seconds': 999,
                'heartbeat_seconds': 999,
                'backends': {
                    'fixture': {
                        'mode': 'request',
                        'location': 'hosted',
                        'url': provider_url + '/v1',
                        'model': 'fixture',
                        'context': 131072,
                        'output': 1024,
                    }
                },
            }
            app = service.application(root / 'state', config, 'http://generated')
            runner, url = await start(app)
            app['service']['url'] = url
            store.atomic_json(root / 'state/controller.json', {'url': url, 'config': app['service']['config']})
            ident = 'pidfd-native'
            original_server_pid = None
            try:
                service.create(
                    app['service'],
                    {
                        'id': ident,
                        'backend': 'fixture',
                        'station': {'directory': str(work), 'tools': []},
                    },
                )

                ready_event = None
                ready_deadline = time.monotonic() + 20.0
                while time.monotonic() < ready_deadline:
                    with contextlib.closing(store.connect(root / 'state')) as db:
                        events = store.events(db, ident)
                        ready_event = next((e for e in events if e['kind'] == 'daemon.ready'), None)
                        if ready_event is not None:
                            inst = store.require(db, 'instances', ident)
                            original_server_pid = inst.get('server_pid')
                            break
                    await asyncio.sleep(0.025)
                self.assertIsNotNone(ready_event, 'native worker did not emit daemon.ready in time')

                worker_pid = ready_event['data']['pid']
                self.assertEqual(app['service']['worker_watchers'][ident][0], worker_pid)
                self.assertTrue(processes.alive(original_server_pid))
                # Recovery can already have launched a replacement by daemon.died.
                # Check only this launch's unit, never the inherited controller scope.
                command = app['service']['children'][ident].args
                scope = next((arg.split('=', 1)[1] + '.scope' for arg in command
                              if arg.startswith('--unit=')), None)

                def scope_loaded():
                    return scope and subprocess.check_output(
                        ['systemctl', '--user', 'show', '-p', 'LoadState', '--value', scope],
                        text=True, timeout=2).strip() != 'not-found'

                if scope:
                    self.assertTrue(scope_loaded())

                killed_at = time.monotonic()
                os.kill(worker_pid, signal.SIGKILL)

                died_event = None
                died_deadline = killed_at + 2.0
                while time.monotonic() < died_deadline:
                    with contextlib.closing(store.connect(root / 'state')) as db:
                        died_event = next(
                            (
                                e for e in store.events(db, ident)
                                if e['kind'] == 'daemon.died' and e['data'].get('pid') == worker_pid
                            ),
                            None,
                        )
                    if died_event is not None:
                        break
                    await asyncio.sleep(0.01)
                elapsed = time.monotonic() - killed_at

                self.assertIsNotNone(died_event, 'expected durable daemon.died after killing worker PID')
                self.assertLess(elapsed, 1.0, f'expected prompt pidfd daemon.died <1s, took {elapsed:.3f}s')
                self.assertEqual(died_event['data']['pid'], worker_pid)
                while time.monotonic() < died_deadline and (
                        processes.alive(original_server_pid) or scope_loaded()):
                    await asyncio.sleep(.02)
                self.assertFalse(processes.alive(original_server_pid))
                self.assertFalse(scope_loaded(), scope)
                original_server_pid = None
            finally:
                with contextlib.suppress(Exception):
                    await service.control(app['service'], ident, 'delete')
                _kill_if_alive(original_server_pid)
                await runner.cleanup()
                await provider_runner.cleanup()


if __name__ == '__main__':
    unittest.main()
