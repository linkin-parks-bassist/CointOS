#!/usr/bin/python3 -I
"""Host-only client. The browser, bot, controller and agent never handle the password."""
import getpass
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys


def keyring(action):
    import gi
    gi.require_version('Secret', '1')
    from gi.repository import Secret

    schema = Secret.Schema.new('org.cointos.Sudo', Secret.SchemaFlags.NONE,
                               {'account': Secret.SchemaAttributeType.STRING})
    attrs = {'account': str(os.getuid())}
    service = Secret.Service.get_sync(Secret.ServiceFlags.OPEN_SESSION, None)
    collection = Secret.Collection.for_alias_sync(service, 'default', Secret.CollectionFlags.NONE, None)
    if not collection or collection.get_locked():
        raise ValueError('unlock the GNOME login keyring first')
    if action == '--enroll':
        if not sys.stdin.isatty():
            raise ValueError('enroll from a trusted interactive terminal')
        print('Processes with access to your unlocked Secret Service can read this credential.', file=sys.stderr)
        password = getpass.getpass('Sudo password to store in the login keyring: ')
        if not password or subprocess.run(['/usr/bin/sudo', '-kS', '-p', '', '--', '/usr/bin/true'],
                                          input=(password + '\n').encode()).returncode:
            raise ValueError('sudo validation failed; credential not stored')
        if not Secret.password_store_sync(schema, attrs, 'default', 'CointOS sudo', password, None):
            raise ValueError('could not store sudo credential')
        print('CointOS sudo enrolled.')
        return
    flags = Secret.SearchFlags.LOAD_SECRETS if action == 'askpass' else Secret.SearchFlags.NONE
    items = collection.search_sync(schema, attrs, flags, None)
    if action == '--forget':
        for item in items:
            item.delete_sync(None)
        print('CointOS sudo credential removed.')
        return
    if not items or (action == 'askpass' and not items[0].get_secret()):
        raise ValueError('run cointos-sudo --enroll once in a trusted terminal (SSH is fine)')
    if action == '--status':
        print('CointOS sudo enrolled; login keyring unlocked.')
    elif action == 'askpass':
        print(items[0].get_secret().get_text())


def _desktop_askpass():
    """Return the local desktop askpass helper when a graphical session is active."""
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        return None
    helper = Path.home() / '.local/bin/sudo-askpass'
    if helper.is_file() and os.access(helper, os.X_OK):
        return helper
    return None


def _parse_args(args):
    """Parse optional cointos-sudo flags without consuming flags belonging to COMMAND."""
    remote = False
    desktop = False
    reason = None
    agent = None
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == '--':
            idx += 1
            break
        if tok == '--remote':
            remote = True
            idx += 1
        elif tok in ('--desktop', '--local'):
            desktop = True
            idx += 1
        elif tok == '--reason':
            if idx + 1 >= len(args):
                raise ValueError('--reason requires text')
            reason = args[idx + 1]
            idx += 2
        elif tok == '--agent':
            if idx + 1 >= len(args):
                raise ValueError('--agent requires a name')
            agent = args[idx + 1]
            idx += 2
        else:
            break
    cmd = args[idx:]
    if not cmd:
        raise ValueError('usage: cointos-sudo [--remote --reason "why root is needed"] COMMAND [ARG ...]')
    if remote and desktop:
        raise ValueError('choose either --remote or --desktop, not both')
    return {'remote': remote, 'desktop': desktop, 'reason': reason, 'agent': agent, 'cmd': cmd}


def approved(arguments, reason, *, agent=None):
    home = Path.home()
    env = (home / '.config/cointos/cointel.env').read_text().splitlines()
    port = next(int(line.split('=', 1)[1]) for line in env if line.startswith('COINTOS_PORT='))
    token = (home / '.local/state/cointos/cointel/token').read_text().strip()
    requester = agent or os.environ.get('COINTOS_AGENT_ID') or os.environ.get('COINTOS_IDENTITY') or 'CointOS agent'
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=320)
    try:
        body = dict(cwd=os.getcwd(), argv=arguments, agent=requester, reason=reason)
        conn.request('POST', '/sudo/request', json.dumps(body),
                     {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        response = conn.getresponse()
        result = json.load(response)
        if response.status != 200 or result.get('approved') is not True:
            raise ValueError(result.get('error', 'sudo authorization denied'))
    finally:
        conn.close()


def main(args):
    if os.environ.get('SUDO_ASKPASS') == __file__ and Path(f'/proc/{os.getppid()}/comm').read_text().strip() == 'sudo':
        keyring('askpass')
    elif args in (['--enroll'], ['--forget'], ['--status']):
        keyring(args[0])
    else:
        parsed = _parse_args(args)
        cmd = parsed['cmd']
        reason = parsed['reason']
        use_remote = parsed['remote'] or (not parsed['desktop'] and os.environ.get('COINTOS_SUDO_REMOTE') == '1')
        askpass = None if use_remote else _desktop_askpass()
        if askpass is not None:
            # Primary path on the desktop: native askpass dialog right where David is working.
            if reason and reason.strip():
                print(f'cointos-sudo: requesting desktop password prompt ({reason.strip()})', file=sys.stderr)
            os.environ['SUDO_ASKPASS'] = str(askpass)
            os.execv('/usr/bin/sudo', ['sudo', '-A', '--', *cmd])
            return
        if parsed['desktop']:
            raise ValueError('desktop sudo-askpass unavailable (no DISPLAY/WAYLAND_DISPLAY or ~/.local/bin/sudo-askpass)')
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('remote approval requires --reason "why root is needed"')
        keyring('check')
        print('Waiting up to five minutes for remote owner approval.', file=sys.stderr)
        approved(cmd, reason, agent=parsed['agent'])
        os.environ['SUDO_ASKPASS'] = __file__
        os.execv('/usr/bin/sudo', ['sudo', '-kA', '--', *cmd])


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except Exception as error:
        sys.exit(f'cointos-sudo: {error}')
