"""The desktop sudo request preserves argv and never consumes password output."""
import sys

import pytest

from cointos import sudo


def test_literal_command_and_host_environment(tmp_path):
    helper = tmp_path / '.local/bin/sudo-askpass'
    helper.parent.mkdir(parents=True)
    helper.write_text('#!/bin/sh\nexit 1\n')
    helper.chmod(0o700)
    arguments = ['sh', '-c', 'printf "%s" "$1"', 'sh', '$(touch unwanted); space']
    argv = sudo.command(arguments, home=tmp_path, cwd='/tmp/a b')
    assert argv == [
        '/usr/bin/systemd-run', '--user', '--pipe', '--wait', '--collect', '--quiet',
        '--service-type=exec', '--working-directory=/tmp/a b',
        f'--setenv=SUDO_ASKPASS={helper}',
        '--', '/usr/bin/sudo', '--askpass', '--', *arguments,
    ]


def test_missing_helper_and_empty_command(tmp_path):
    with pytest.raises(ValueError, match='usage:'):
        sudo.command([], home=tmp_path)
    with pytest.raises(ValueError, match='not executable'):
        sudo.command(['true'], home=tmp_path)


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
