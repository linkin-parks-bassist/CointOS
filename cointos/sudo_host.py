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


def approved(arguments, reason):
    home = Path.home()
    env = (home / '.config/cointos/cointel.env').read_text().splitlines()
    port = next(int(line.split('=', 1)[1]) for line in env if line.startswith('COINTOS_PORT='))
    token = (home / '.local/state/cointos/cointel/token').read_text().strip()
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=320)
    try:
        body = dict(cwd=os.getcwd(), argv=arguments, agent='cointelamateur', reason=reason)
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
        if len(args) < 3 or args[0] != '--reason' or not args[1].strip():
            raise ValueError('usage: cointos-sudo --reason "why root is needed" COMMAND [ARG ...]')
        reason, args = args[1], args[2:]
        keyring('check')
        print('Waiting up to five minutes for owner approval.', file=sys.stderr)
        approved(args, reason)
        os.environ['SUDO_ASKPASS'] = __file__
        os.execv('/usr/bin/sudo', ['sudo', '-kA', '--', *args])


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except Exception as error:
        sys.exit(f'cointos-sudo: {error}')
