"""Request desktop sudo authentication outside a native worker's namespace."""
import os
from pathlib import Path
import subprocess
import sys


def command(arguments, *, home=None, cwd=None):
    """Keep command arguments literal and let the desktop manager supply its session."""
    if not arguments:
        raise ValueError('usage: cointos-sudo COMMAND [ARG ...]')
    helper = (Path(home) if home is not None else Path.home()) / '.local/bin/sudo-askpass'
    if not helper.is_file() or not os.access(helper, os.X_OK):
        raise ValueError(f'askpass helper is not executable: {helper}')
    return [
        '/usr/bin/systemd-run', '--user', '--pipe', '--wait', '--collect', '--quiet',
        '--service-type=exec', f'--working-directory={cwd or os.getcwd()}',
        f'--setenv=SUDO_ASKPASS={helper}',
        '--', '/usr/bin/sudo', '--askpass', '--', *arguments,
    ]


def main():
    try:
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
