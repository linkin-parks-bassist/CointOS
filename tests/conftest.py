"""Keep the quick suite quick.

The default run (`scripts/test`) excludes `@pytest.mark.slow`. Any quick test
slower than COINTOS_QUICK_LIMIT seconds (default 0.1) fails the run with its
name, so a slow test is either made synthetic or marked slow on purpose.
"""
import asyncio
import gc
import os
import shutil
import tempfile
import unittest

import pytest

LIMIT = float(os.environ.get('COINTOS_QUICK_LIMIT', '0.1'))

_too_slow = []
_TMP = None


def _quiet_asyncio_runner(self):
    """unittest forces asyncio debug mode, which captures a stack for every callback."""
    assert self._asyncioRunner is None, 'asyncio runner is already initialized'
    self._asyncioRunner = asyncio.Runner(debug=False)


def pytest_configure(config):
    """Put every test temp directory on tmpfs so SQLite commits and fsyncs are free."""
    global _TMP
    unittest.IsolatedAsyncioTestCase._setupAsyncioRunner = _quiet_asyncio_runner
    if os.path.isdir('/dev/shm') and os.access('/dev/shm', os.W_OK):
        _TMP = tempfile.mkdtemp(prefix='cointos-tests-', dir='/dev/shm')
        os.environ['TMPDIR'] = _TMP
        tempfile.tempdir = _TMP


@pytest.fixture(scope='session', autouse=True)
def _quick_gc(request):
    # A full collection scans the entire imported suite (up to 80 ms per
    # worker). Collect it once up front and keep young collections frequent.
    if request.config.getoption('markexpr') != 'not slow':
        yield
        return
    thresholds = gc.get_threshold()
    gc.collect()
    gc.set_threshold(*thresholds[:2], 50)
    yield
    gc.set_threshold(*thresholds)


def pytest_unconfigure(config):
    if _TMP:
        shutil.rmtree(_TMP, ignore_errors=True)


class _KnowledgeSubprocess:
    """cointos.knowledge's view of subprocess: kt is a stub, fake CLI scripts run in-process."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def run(self, argv, *args, **kwargs):
        from tests import kt_inprocess, kt_stub
        if isinstance(argv, (list, tuple)) and argv:
            options = dict(cwd=kwargs.get('cwd'), env=kwargs.get('env'), input=kwargs.get('input'))
            if os.path.basename(str(argv[0])) == 'kt':
                return kt_stub.run(argv, **options)
            if kt_inprocess.python_script(str(argv[0])):
                return kt_inprocess.run(argv, **options)
        return self._real.run(argv, *args, **kwargs)


@pytest.fixture(autouse=True)
def _kt_in_process(request, monkeypatch):
    """Quick tests never spawn kt: CointOS logic does not depend on kt's internals."""
    if request.node.get_closest_marker('slow'):
        return
    import subprocess
    from cointos import knowledge
    monkeypatch.setattr(knowledge, 'subprocess', _KnowledgeSubprocess(subprocess))


@pytest.fixture(autouse=True)
def _runtime_in_process(request, monkeypatch):
    """Quick tests reach in-process fake schedulers without a loopback HTTP round trip."""
    if request.node.get_closest_marker('slow'):
        yield
        return
    from cointos import service
    from tests import inprocess_http
    inprocess_http.reset()
    inprocess_http.install(monkeypatch)
    real = service.runtime

    async def runtime(svc, action, body=None):
        handler = inprocess_http.handler_for(svc.get('config', {}).get('scheduler_url'))
        if handler is None:
            return await real(svc, action, body)
        return await inprocess_http.call(handler, action, svc['runtime_token'], body)

    monkeypatch.setattr(service, 'runtime', runtime)
    yield
    inprocess_http.reset()


FAST = 0.001


def _fast_config(config):
    """Near-zero poll, retry and reconnect waits for quick tests.

    A poll interval of a second or more is a deliberate "no polling" setting that
    proves a path is event-driven, so it is left alone; shorter ones become 1 ms.
    Explicit retry backoffs are left as set, since tests assert on their pacing.
    """
    config = dict(config or {})
    if isinstance(config.get('poll_seconds'), (int, float)) and config['poll_seconds'] < 1:
        config['poll_seconds'] = FAST
    for key in ('push_retry_seconds', 'lifecycle_reconnect_seconds'):
        config.setdefault(key, FAST)
    return config


@pytest.fixture(autouse=True)
def _fast_waits(request, monkeypatch):
    if request.node.get_closest_marker('slow'):
        return
    from cointos import runtime_feed, service as events_service
    from cointos_scheduler import service as scheduler_service
    for module in (events_service, scheduler_service):
        real = module.application
        monkeypatch.setattr(module, 'application',
                            lambda root, config, url, __real=real: __real(root, _fast_config(config), url))
    defaults = dict(runtime_feed.iter_lifecycle_events.__kwdefaults__ or {})
    monkeypatch.setattr(runtime_feed.iter_lifecycle_events, '__kwdefaults__',
                        {**defaults, 'reconnect_delay': FAST, 'max_reconnect_delay': max(FAST, 0.05)})


def pytest_runtest_logreport(report):
    if report.when == 'call' and 'slow' not in report.keywords and report.duration > LIMIT:
        _too_slow.append((report.nodeid, report.duration))


def pytest_terminal_summary(terminalreporter):
    if _too_slow:
        terminalreporter.section('quick tests over %.1fs: make them synthetic or mark @pytest.mark.slow' % LIMIT, red=True)
        for nodeid, duration in sorted(_too_slow, key=lambda item: -item[1]):
            terminalreporter.write_line('%6.1fs  %s' % (duration, nodeid))


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    if _too_slow and session.config.getoption('markexpr') == 'not slow' and exitstatus == 0:
        session.exitstatus = 1
