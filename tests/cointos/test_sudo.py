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


def test_desktop_askpass_is_primary_and_remote_is_opt_in(monkeypatch, tmp_path):
    from cointos import sudo_host

    fake_askpass = tmp_path / 'sudo-askpass'
    fake_askpass.write_text('#!/bin/sh\necho pw\n')
    fake_askpass.chmod(0o700)

    execs = []
    remote_calls = []

    monkeypatch.setattr(sudo_host, '_desktop_askpass', lambda: fake_askpass)
    monkeypatch.setattr(sudo_host, 'keyring', lambda action: remote_calls.append(('keyring', action)))
    monkeypatch.setattr(sudo_host, 'approved', lambda cmd, reason, agent=None: remote_calls.append(('approved', cmd, reason, agent)))
    monkeypatch.setattr(sudo_host.os, 'execv', lambda exe, argv: execs.append((exe, argv, sudo_host.os.environ.get('SUDO_ASKPASS'))))
    monkeypatch.delenv('COINTOS_SUDO_REMOTE', raising=False)

    # 1. Default invocation on desktop uses local askpass, never Telegram/remote approval.
    sudo_host.main(['--reason', 'install pkg', '/usr/bin/true'])
    assert remote_calls == []
    assert execs[-1] == ('/usr/bin/sudo', ['sudo', '-A', '--', '/usr/bin/true'], str(fake_askpass))

    # 2. Explicit --remote opts into Telegram/dashboard approval without touching desktop askpass.
    sudo_host.main(['--remote', '--agent', 'cointelamateur', '--reason', 'restart unit', '/usr/bin/true'])
    assert remote_calls == [
        ('keyring', 'check'),
        ('approved', ['/usr/bin/true'], 'restart unit', 'cointelamateur'),
    ]
    assert execs[-1] == ('/usr/bin/sudo', ['sudo', '-kA', '--', '/usr/bin/true'], sudo_host.__file__)

    # 3. Headless fallback (no desktop askpass) uses remote approval when --reason is supplied.
    remote_calls.clear()
    monkeypatch.setattr(sudo_host, '_desktop_askpass', lambda: None)
    sudo_host.main(['--reason', 'away from desk', '/usr/bin/true'])
    assert remote_calls == [
        ('keyring', 'check'),
        ('approved', ['/usr/bin/true'], 'away from desk', None),
    ]
