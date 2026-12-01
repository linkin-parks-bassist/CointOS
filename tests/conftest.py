"""Keep the quick suite quick.

The default run (`scripts/test`) excludes `@pytest.mark.slow`. Any quick test
slower than COINTOS_QUICK_LIMIT seconds (default 2) fails the run with its
name, so a slow test is either made synthetic or marked slow on purpose.
"""
import os

import pytest

LIMIT = float(os.environ.get('COINTOS_QUICK_LIMIT', '2'))
_too_slow = []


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
