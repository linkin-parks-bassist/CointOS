"""The host sudo request preserves argv and never consumes password output."""
from pathlib import Path
import sys

import pytest

from cointos import sudo
from cointos import trial


def test_confined_service_control_uses_host_user_manager(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return type('Result', (), {'returncode': 1, 'stderr': 'Failed to connect to bus'})()

    monkeypatch.setattr(trial.subprocess, 'run', run)
    trial._systemctl_user(['status', 'test.service'])
    assert calls[1][0] == '/usr/bin/systemd-run'
    assert calls[1][-4:] == ['/usr/bin/systemctl', '--user', 'status', 'test.service']


def test_literal_command_and_host_environment(tmp_path):
    helper = Path(sudo.__file__).with_name('sudo_host.py').resolve()
    arguments = ['sh', '-c', 'printf "%s" "$1"', 'sh', '$(touch unwanted); space']
    argv = sudo.command(arguments, cwd='/tmp/a b')
    assert argv == [
        '/usr/bin/systemd-run', '--user', '--pipe', '--wait', '--collect', '--quiet',
        '--service-type=exec', '--working-directory=/tmp/a b',
        '--', '/usr/bin/python3', '-I', str(helper), *arguments,
    ]


def test_empty_command():
    with pytest.raises(ValueError, match='usage:'):
        sudo.command([])


def test_exit_status_and_inherited_io(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['cointos-sudo', '/usr/bin/false'])
    monkeypatch.setattr(sudo, 'command', lambda args: ['generated', *args])
    calls = []

    def run(argv):
        calls.append(argv)
        return type('Result', (), {'returncode': 23})()

    monkeypatch.setattr(sudo.subprocess, 'run', run)
    with pytest.raises(SystemExit) as result:
        sudo.main()
    assert result.value.code == 23
    assert calls == [['generated', '/usr/bin/false']]
