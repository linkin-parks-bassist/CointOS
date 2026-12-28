"""Launch the remote sudo client in the host user manager."""
import os
from pathlib import Path
import subprocess
import sys


def command(arguments, *, cwd=None):
    """Keep command arguments literal and let the desktop manager supply its session."""
    if not arguments:
        raise ValueError('usage: cointos-sudo --reason WHY COMMAND [ARG ...]')
    helper = Path(__file__).with_name('sudo_host.py').resolve()
    env_flags = [
        f'--setenv={k}={os.environ[k]}'
        for k in ('COINTOS_SUDO_REMOTE', 'COINTOS_AGENT_ID', 'COINTOS_IDENTITY')
        if os.environ.get(k)
    ]
    return [
        '/usr/bin/systemd-run', '--user', '--pipe', '--wait', '--collect', '--quiet',
        '--service-type=exec', f'--working-directory={cwd or os.getcwd()}',
        *env_flags,
        '--', '/usr/bin/python3', '-I', str(helper), *arguments,
    ]


def main():
    try:
        if sys.argv[1:] == ['--enroll']:
            # A human enrolls directly on a trusted terminal, including SSH.
            argv = ['/usr/bin/python3', '-I', str(Path(__file__).with_name('sudo_host.py')), *sys.argv[1:]]
        else:
            argv = command(sys.argv[1:])
        # Inherit command I/O directly. Only sudo invokes the password helper;
        # its password output never enters this process or the agent transcript.
        result = subprocess.run(argv)
    except (OSError, ValueError) as error:
        print(f'cointos-sudo: {error}', file=sys.stderr)
        raise SystemExit(1)
    raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
