"""Exercise idle admission against OS locks, actual controller HTTP and process trees."""
import asyncio
import fcntl
import json
from pathlib import Path
import socket
import sys
import time
from unittest.mock import patch

import pytest
from aiohttp import web

from cointos_scheduler import service
from tests.scheduler.test_inference_recovery import InferenceHTTPFixture, _sse_chunk
from tests.scheduler.test_runtime import start


WORK = '''
import fcntl, os, pathlib, signal, sys, time
name, mode = sys.argv[1:]
file = pathlib.Path
lock = open(name + '.lock', 'a')
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
def stop(*args):
    file(name + '.term').touch()
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
if mode == 'ignore':
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == 'fork':
    if not os.fork():
        os.setsid()
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        file(name + '.child').write_text(str(os.getpid()))
        signal.pause()
    while not file(name + '.child').exists(): time.sleep(.002)
with open(name + '.pids', 'a') as f: print(os.getpid(), file=f)
if mode == 'startup': time.sleep(10)
file(name + '.cgroup').write_text(file('/proc/self/cgroup').read_text())
file(name + '.ready').touch()
signal.pause()
'''


async def until(predicate, timeout=4):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(.005)


@pytest.mark.slow
class BackgroundHTTP(InferenceHTTPFixture):
    async def setup_controller(self, direct=False, location='local', **settings):
        self.release = asyncio.Event()
        self.entered = asyncio.Event()

        async def provider(request):
            self.free_on_entry = self.free('train')
            self.entered.set()
            await self.release.wait()
            return web.Response(body=_sse_chunk('ok') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                                content_type='text/event-stream')

        upstream = web.Application()
        upstream.router.add_post('/v1/chat/completions', provider)
        runner, url = await start(upstream)
        self.addAsyncCleanup(runner.cleanup)
        self.app, self.runner, self.url = await self.start_runtime(url, location=location,
            extra_config={'background_grace_seconds': .15, **settings})
        self.addAsyncCleanup(self.release.set)
        svc = self.app['service']
        svc['config']['backends']['fixture']['upstream_scheduler'] = direct
        self.headers = {'Authorization': 'Bearer ' + svc['token']}
        self._create_instance(self.app)

    def free(self, name):
        with (self.work / (name + '.lock')).open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

    async def api(self, path='background', body=None, status=200):
        async with self.http.request('POST' if body is not None else 'GET', self.url + '/' + path,
                                     headers=self.headers, json=body) as response:
            self.assertEqual(response.status, status, await response.text())
            return await response.json()

    async def submit(self, name='train', mode='normal', **extra):
        return await self.api(body={'id': name, 'argv': [sys.executable, '-c', WORK, name, mode],
                                    'cwd': str(self.work), **extra})

    async def chat(self):
        async with self.http.post(self.url + '/v1/chat/completions', headers=self._auth(self.app),
                json={'stream': True, 'messages': [{'role': 'user', 'content': 'hello'}]}) as response:
            self.assertEqual(response.status, 200, await response.text())

    async def check_eviction(self, mode, direct=False):
        await self.setup_controller(direct)
        await self.submit(mode=mode)
        pids = self.work / 'train.pids'
        await until(lambda: pids.exists() and pids.read_text())
        self.assertFalse(self.free('train'))
        before = time.monotonic()
        chat = asyncio.create_task(self.chat())
        await until(lambda: self.free('train'))
        latency = time.monotonic() - before
        print(f'{mode}: request to lock release {latency:.4f}s')
        self.assertLess(latency, 1.5)
        await asyncio.wait_for(self.entered.wait(), 2)
        self.assertTrue(self.free_on_entry)
        if mode in ('ignore', 'fork'):
            self.assertGreaterEqual(latency, .14)
        if mode == 'fork':
            child = int((self.work / 'train.child').read_text())
            self.assertFalse(Path(f'/proc/{child}').exists())
        if mode == 'startup':
            self.assertFalse((self.work / 'train.ready').exists())
        if mode != 'ignore':
            self.assertTrue((self.work / 'train.term').exists())
        await self.submit('second', priority=.1)
        report = (await self.api('telemetry'))['background']
        self.assertTrue(report['contended'])
        self.assertNotIn(WORK, json.dumps(report))
        self.assertEqual([j['waiting_for'] for j in report['jobs']], ['foreground'] * 2)
        self.assertEqual((await self.api('background/second/stop', {}))['state'], 'stopped')
        self.release.set()
        await chat
        await until(lambda: len(pids.read_text().split()) == 2)
        self.assertNotEqual(*pids.read_text().split())
        self.assertFalse((self.work / 'second.pids').exists())
        await self.api('background/train/stop', {})
        await until(lambda: self.free('train'))

    async def test_term_and_requeue(self):
        await self.check_eviction('normal')

    async def test_direct_local_ignores_term(self):
        await self.check_eviction('ignore', direct=True)

    async def test_mid_startup(self):
        await self.check_eviction('startup')

    async def test_forked_new_session_survives_term(self):
        await self.check_eviction('fork')

    async def test_hosted_does_not_evict_and_cap_orders_waiters(self):
        await self.setup_controller(location='hosted', max_concurrent_background=2, background_priority=3)
        self.assertEqual((await self.submit())['priority'], 3)
        await self.submit('two')
        await until(lambda: (self.work / 'train.ready').exists() and (self.work / 'two.ready').exists())
        self.assertFalse(self.free('two'))
        chat = asyncio.create_task(self.chat())
        await asyncio.wait_for(self.entered.wait(), 2)
        self.assertFalse(self.free_on_entry)
        await self.submit('low')
        await self.submit('high', priority=4)
        self.assertEqual((await self.api())['jobs'][-1]['waiting_for'], 'capacity')
        await self.api('background/two/stop', {})
        await until((self.work / 'high.ready').exists)
        self.assertFalse(self.free('high'))
        self.assertFalse((self.work / 'low.pids').exists())
        self.release.set()
        await chat

    async def test_real_workload_in_worker_slice(self):
        await self.setup_controller()
        svc = self.app['service']
        if service.worker_launch_command(svc, 'example')[0] != 'systemd-run':
            self.skipTest('requires a systemd user manager')
        await self.submit()
        await until((self.work / 'train.ready').exists)
        cgroup = (self.work / 'train.cgroup').read_text().strip().split('::', 1)[1]
        self.assertIn('/cointos-workers.slice/cointos-background-', cgroup)
        scope = Path('/sys/fs/cgroup') / cgroup.lstrip('/')
        for key, limit in [('memory.high', service.WORKER_MEMORY_HIGH),
                           ('memory.max', service.WORKER_MEMORY_MAX),
                           ('memory.swap.max', service.WORKER_MEMORY_SWAP_MAX)]:
            self.assertEqual(int((scope / key).read_text()), int(limit[:-1]) * 1024 ** 3)
        await self.api('background/train/stop', {})
        await until(lambda: not scope.exists())

    async def test_queued_before_dispatch_and_stop_during_eviction(self):
        await self.setup_controller()
        await self.submit(mode='ignore')
        await until((self.work / 'train.ready').exists)
        release_dispatch = asyncio.Event()
        queued = asyncio.Event()
        dispatch = service.dispatch_pool

        async def delayed(svc, name):
            queued.set()
            await release_dispatch.wait()
            await dispatch(svc, name)

        with patch.object(service, 'dispatch_pool', delayed):
            chat = asyncio.create_task(self.chat())
            await asyncio.wait_for(queued.wait(), 2)
            await self.submit('other')
            await until(lambda: (self.app['service']['background'].jobs['train']['state'] == 'evicting'))
            await self.api('background/train/stop', {})
            await until(lambda: self.free('train'))
            self.assertFalse(self.entered.is_set())
            self.assertEqual((await self.api())['jobs'][1]['waiting_for'], 'foreground')
            release_dispatch.set()
            self.release.set()
            await chat
        await until((self.work / 'other.ready').exists)
        self.assertEqual((await self.api())['jobs'][0]['state'], 'stopped')
        self.assertEqual(len((self.work / 'train.pids').read_text().split()), 1)

    async def test_clean_shutdown_requeues_without_reviving_stop(self):
        await self.setup_controller()
        await self.submit()
        await until((self.work / 'train.ready').exists)
        await self.submit('cancelled')
        await self.api('background/cancelled/stop', {})
        await self.runner.cleanup()
        self.assertTrue(self.free('train'))
        self.app, _, self.url = await self.start_runtime('http://127.0.0.1:1', location='local')
        await until(lambda: len((self.work / 'train.pids').read_text().split()) == 2)
        self.assertEqual([j['state'] for j in (await self.api())['jobs']], ['running', 'stopped'])

    async def test_receipts_auth_and_failures(self):
        await self.setup_controller()
        async with self.http.get(self.url + '/background', headers=self._auth(self.app)) as response:
            self.assertEqual(response.status, 401)
        await self.api(body={'argv': 'shell text'}, status=400)
        spec = {'cwd': str(self.work), 'id': 'once', 'argv': [sys.executable, '-c',
                "open('done','a').write('x')"]}
        await self.api(body=spec)
        await self.api(body={**spec, 'argv': ['false']}, status=400)
        await self.api(body={**spec, 'id': 'bad', 'argv': ['/no/such/executable']})
        async with asyncio.timeout(4):
            while [j['state'] for j in (await self.api())['jobs']] != ['complete', 'failed']:
                await asyncio.sleep(.01)
        self.assertEqual((await self.api(body=spec))['attempts'], 1)
        self.assertEqual((self.work / 'done').read_text(), 'x')

    async def test_controller_sigkill_and_cli(self):
        root = self.root / 'isolated'
        config = self.root / 'config.json'
        config.write_text(json.dumps({'backends': {}, 'background_grace_seconds': .2}))
        cli = [sys.executable, '-m', 'cointos_scheduler.cli']

        async def serve():
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            proc = await asyncio.create_subprocess_exec(*cli, 'serve', '--root', str(root),
                '--config', str(config), '--port', str(port))

            async def cleanup():
                if proc.returncode is None:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), 5)
            self.addAsyncCleanup(cleanup)
            self.url = f'http://127.0.0.1:{port}'
            async with asyncio.timeout(5):
                while True:
                    try:
                        async with self.http.get(self.url + '/health') as response:
                            if response.status == 200:
                                break
                    except OSError:
                        pass
                    await asyncio.sleep(.02)
            self.headers = {'Authorization': 'Bearer ' + (root / 'token').read_text().strip()}
            return proc

        async def command(*args):
            proc = await asyncio.create_subprocess_exec(*cli, 'background', '--root', str(root),
                *args, stdout=asyncio.subprocess.PIPE)
            out, _ = await proc.communicate()
            self.assertEqual(proc.returncode, 0)
            return json.loads(out)

        controller = await serve()
        await command('submit', '--id', 'train', '--', sys.executable, '-c', WORK,
                      str(self.work / 'train'), 'ignore')
        pids = self.work / 'train.pids'
        await until(lambda: pids.exists() and pids.read_text())
        await self.submit('waiting', priority=.1)
        controller.kill()
        await controller.wait()
        await serve()
        await until(lambda: len(pids.read_text().split()) == 2)
        first, second = pids.read_text().split()
        self.assertNotEqual(first, second)
        self.assertFalse(Path('/proc', first).exists())
        self.assertFalse(self.free('train'))
        self.assertEqual((await command('list'))['jobs'][0]['attempts'], 2)
        await command('stop', 'train')
        await until((self.work / 'waiting.ready').exists)
        self.assertFalse(self.free('waiting'))
        await command('stop', 'waiting')
        await until(lambda: self.free('waiting'))


@pytest.mark.parametrize('key,invalid', [('max_concurrent_background', -1), ('background_priority', 0),
                                         ('background_grace_seconds', float('inf'))])
def test_invalid_background_settings(tmp_path, key, invalid):
    with pytest.raises(ValueError):
        service.application(tmp_path, {'backends': {}, key: invalid}, 'http://generated')


def test_zero_limit_and_replay_with_changed_default(tmp_path):
    async def run():
        app = service.application(tmp_path, {'backends': {}, 'max_concurrent_background': 0}, 'http://generated')
        runner, _ = await start(app)
        spec = {'id': 'deferred', 'argv': ['/bin/false'], 'cwd': str(tmp_path)}
        try:
            bg = app['service']['background']
            accepted = bg.submit(spec)
            await asyncio.sleep(0)
            assert bg.snapshot()['jobs'][0]['waiting_for'] == 'capacity'
        finally:
            await runner.cleanup()
        replacement = service.application(tmp_path, {'backends': {}, 'background_priority': 5}, 'http://generated')
        bg = replacement['service']['background']
        await bg.recover()
        assert bg.submit(spec) == accepted
        assert bg.stop('deferred')['state'] == 'stopped'
    asyncio.run(run())
