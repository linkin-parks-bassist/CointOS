"""Single event-loop authority for foreign jobs. No changes to inference selection."""
import asyncio
import contextlib
import fcntl
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time

from . import scheduler, store


class Background:
    def __init__(self, service, bounded_scope):
        self.bounded_scope = bounded_scope
        self.service = service
        self.root = service['root']
        config = service['config']
        self.limit = config.get('max_concurrent_background', 1)
        self.priority = config.get('background_priority', 1)
        self.grace = config.get('background_grace_seconds', 1.)
        scheduler.validate(self.priority)
        if type(self.limit) is not int or self.limit < 0:
            raise ValueError('max_concurrent_background must be a nonnegative integer')
        if type(self.grace) not in (int, float) or not 0 <= self.grace <= 60:
            raise ValueError('background_grace_seconds must be between 0 and 60')
        self.jobs = {}
        self.guards = {}
        self.executing = set()
        self.wake = asyncio.Event()
        self.empty = asyncio.Event()
        self.empty.set()
        self.lock = self.root / 'background.lock'

    def save(self, job, **changes):
        updated = {**job, **changes, 'updated_at': time.time()}
        with store.transaction(self.root) as db:
            store.put(db, 'background', updated['id'], updated)
        self.jobs[updated['id']] = updated
        return updated

    def submit(self, body):
        if not isinstance(body, dict):
            raise ValueError('expected a background job object')
        argv, cwd = body.get('argv'), body.get('cwd')
        if not isinstance(argv, list) or not argv or not all(
                isinstance(x, str) and '\0' not in x for x in argv) or not argv[0]:
            raise ValueError('argv must be a nonempty command array')
        ident = body.get('id', store.identifier('bg'))
        if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', ident):
            raise ValueError('use an alphanumeric job id with optional - or _')
        previous = self.jobs.get(ident)
        priority = body.get('priority', previous['priority'] if previous else self.priority)
        scheduler.validate(priority)
        spec = dict(id=ident, argv=argv, cwd=cwd, priority=priority)
        if previous:
            if any(previous[k] != v for k, v in spec.items()):
                raise ValueError('background id already used for another command')
            return previous
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
            raise ValueError('cwd must be an existing absolute directory')
        job = self.save(spec, state='queued', attempts=0)
        self.wake.set()
        return job

    def stop(self, ident):
        job = self.jobs[ident]
        if ident in self.guards:
            job = self.save(job, state='stopping')
            self.guards[ident].stdin.close()
        elif job['state'] == 'queued':
            job = self.save(job, state='stopped')
        self.wake.set()
        return job

    def contended(self):
        return bool(self.executing) or any(
            job.get('backend', {}).get('location', name) == 'local' and not job.get('paused')
            and (job.get('future') is None or not job['future'].done())
            for name, pool in self.service['pools'].items() for job in pool.values())

    def snapshot(self, *, details=False):
        busy = self.contended()
        rows = []
        for job in self.jobs.values():
            if details:
                row = job.copy()
            elif job['state'] in ('queued', 'running', 'evicting', 'stopping'):
                row = {k: job[k] for k in ('id', 'state', 'attempts', 'priority')}
            else:
                continue
            if job['state'] == 'queued':
                row['waiting_for'] = 'foreground' if busy else 'capacity' if len(self.guards) >= self.limit else 'dispatch'
            rows.append(row)
        return dict(jobs=rows, contended=busy, limit=self.limit, grace_seconds=self.grace,
                    default_priority=self.priority)

    def changed(self):
        # Revoke all pipes before doing any disk I/O. Even a short-lived arrival
        # must evict, regardless of when the next dispatch coroutine runs.
        if not self.jobs:
            return
        if self.guards and self.contended():
            for guard in self.guards.values():
                guard.stdin.close()
        self.wake.set()

    @contextlib.asynccontextmanager
    async def foreground(self):
        task = asyncio.current_task()
        self.executing.add(task)
        try:
            self.changed()
            try:
                if not self.empty.is_set():
                    await asyncio.wait_for(self.empty.wait(), self.grace + 3)
            except asyncio.TimeoutError:
                raise RuntimeError('background eviction timed out; GPU release uncertain') from None
            yield
        finally:
            self.executing.remove(task)
            if self.jobs:
                self.wake.set()

    def receipt(self, job):
        return self.root / f"background-{job['id']}-{job['attempts']}.json"

    def launch(self, job):
        job = self.save(job, state='running', attempts=job['attempts'] + 1)
        # Keep the reaper in the controller cgroup so it can report a scoped
        # workload OOM. Use a fresh unit even if systemd is collecting the last.
        command = self.bounded_scope(self.service, f"{job['id']}-{job['attempts']}",
                                     job['argv'], kind='background')
        try:
            with self.lock.open('a') as lease:
                fcntl.flock(lease, fcntl.LOCK_SH)
                guard = subprocess.Popen([
                    sys.executable, '-I', '-S', str(Path(__file__).with_name('background_guard.py')),
                    str(self.receipt(job)), str(self.grace), *command],
                    cwd=job['cwd'], stdin=subprocess.PIPE, start_new_session=True,
                    pass_fds=(lease.fileno(),))
        except OSError as error:
            self.save(job, state='failed', error=str(error))
            return
        self.guards[job['id']] = guard
        self.empty.clear()
        try:
            fd = os.pidfd_open(guard.pid)
        except OSError:
            # A transient file descriptor shortage must not lose the child.
            self.wake.set()
        else:
            asyncio.get_running_loop().add_reader(fd, self.exited, fd)

    def exited(self, fd):
        asyncio.get_running_loop().remove_reader(fd)
        os.close(fd)
        self.wake.set()

    def settle(self, job):
        receipt = self.receipt(job)
        try:
            result = json.loads(receipt.read_text())
        except (FileNotFoundError, ValueError):
            result = {'error': 'missing supervisor receipt; completion uncertain, not replaying'}
        revoked = result.pop('revoked', False)
        if job['state'] == 'stopping':
            state = 'stopped'
        elif revoked:
            state = 'queued'
        else:
            state = 'complete' if result.get('exit_code') == 0 else 'failed'
        self.save(job, state=state, **result)
        receipt.unlink(missing_ok=True)

    async def recover(self):
        # A prior controller can die between fork and publishing a PID. The
        # inherited lease covers that window without signalling recycled PIDs.
        with self.lock.open('a') as lease:
            deadline = time.monotonic() + 65
            while True:
                try:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise RuntimeError('previous background workload has not released its lease')
                    await asyncio.sleep(.02)
        with contextlib.closing(store.reader(self.root)) as db:
            for job in store.all_records(db, 'background'):
                self.jobs[job['id']] = job
                if job['state'] in ('running', 'evicting', 'stopping'):
                    self.settle(job)

    async def run(self):
        while True:
            self.wake.clear()
            closing = self.service['closing']
            for ident, guard in list(self.guards.items()):
                job = self.jobs[ident]
                if guard.poll() is not None:
                    guard.stdin.close()
                    self.settle(job)
                    del self.guards[ident]
                elif closing or guard.stdin.closed:
                    guard.stdin.close()
                    if job['state'] == 'running':
                        self.save(job, state='evicting')
            if not self.guards:
                self.empty.set()
                if closing:
                    return
            if not closing and len(self.guards) < self.limit and not self.contended():
                queued = [j for j in self.jobs.values() if j['state'] == 'queued']
                if queued:
                    self.launch(max(queued, key=lambda j: (j['priority'], -j['updated_at'])))
                    await asyncio.sleep(0)
                    continue
            if self.guards:
                # Backstop a missed pidfd registration, not an admission timer.
                try:
                    await asyncio.wait_for(self.wake.wait(), 1.)
                except asyncio.TimeoutError:
                    pass
            else:
                await self.wake.wait()


def claim(service, backend):
    if backend.get('location') == 'local' and 'background' in service:
        return service['background'].foreground()
    return contextlib.nullcontext()
