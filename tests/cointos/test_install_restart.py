from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import runpy
import subprocess
import sys
from unittest.mock import patch

from cointos import health_guardian as guardian, trial


INSTALL = Path(__file__).resolve().parents[2] / 'scripts/install'


def test_install_restart_window(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(guardian, 'GUARDIAN_UNIT', tmp_path)
    install = runpy.run_path(str(INSTALL))
    monkeypatch.setattr(sys, 'argv', ['install', '--restart', '--profile', 'demo'])
    trace = []
    name = guardian.window_unit(os.getuid(), 'demo')
    description = None

    def run(args, **kwargs):
        nonlocal description
        output = ''
        if Path(args[0]).name == 'cointos':
            with patch.object(sys, 'argv', list(args)), redirect_stdout(StringIO()) as buf:
                trial.main()
                output = buf.getvalue()
        elif args[:2] == ['/usr/bin/systemd-run', '--system']:
            assert name in args and args[-1] == '300'
            description = args[args.index('--description') + 1]
            trace.append('begin')
        elif args[:2] == ['/usr/bin/systemctl', '--system']:
            if args[2] == 'list-units':
                output = name + ' loaded active running' if description else ''
            elif args[2] == 'show':
                output = 'ActiveState=active\nTransient=yes\nDescription=' + description
            else:
                assert args[2:] == ['stop', name]
                description = None
                trace.append('end')
        else:
            assert list(args[:3]) == ['systemctl', '--user', 'restart']
            window = guardian.read_window(os.getuid(), 'demo', True)
            assert window['targets'] == ['cointos', 'scheduler']
            trace.append(args[3])
        return subprocess.CompletedProcess(args, 0, output, '')

    def healthy(url):
        assert description
        trace.append(url)
        return True

    with patch.object(subprocess, 'run', side_effect=run), \
         patch.dict(install['main'].__globals__, ensure_venv=lambda **kw: None,
                    install_units=lambda: [], check_linger=lambda: '',
                    service_active=lambda unit: False,
                    profile_urls=lambda profile: ('runtime', 'events'), wait_health=healthy):
        install['main']()
    assert trace == ['begin', 'cointos-scheduler@demo.service', 'cointos@demo.service',
                     'runtime', 'events', 'end']


def test_install_reports_failed_window(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('HOME', str(tmp_path))
    install = runpy.run_path(str(INSTALL))
    with patch.object(subprocess, 'run', side_effect=[
        subprocess.CompletedProcess([], 0, 'null\n'),
        subprocess.CalledProcessError(1, 'systemd-run'),
    ]):
        assert not install['maintenance']('demo', 'begin', ['scheduler'], reason='deploy')
    assert 'could not begin restart maintenance' in capsys.readouterr().err
