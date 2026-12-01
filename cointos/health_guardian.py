"""Root-owned availability guard; uses stdlib and never runs inference or model code.

Install a snapshot outside the checkout. All user service commands drop privileges.
"""
import argparse
import logging
import pwd
import subprocess
import time

LOG = logging.getLogger('cointos-health-guardian')


def service_command(user, uid, *args):
    return ['/usr/sbin/runuser', '-u', user, '--', '/usr/bin/env',
            f'XDG_RUNTIME_DIR=/run/user/{uid}',
            f'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus',
            '/usr/bin/systemctl', '--user', *args]


def reconcile(user, uid, units, run=subprocess.run):
    for unit in units:
        try:
            result = run(service_command(user, uid, 'is-active', unit),
                         capture_output=True, text=True, timeout=10)
            if result.stdout.strip() in ('active', 'activating', 'reloading'):
                continue
            LOG.error('Restoring unavailable user service %s (%s)', unit, result.stdout.strip())
            run(service_command(user, uid, 'start', '--no-block', unit),
                check=True, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            LOG.exception('Cannot restore %s; continuing with other services', unit)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user', required=True)
    parser.add_argument('--profile', required=True)
    args = parser.parse_args()
    if not args.profile.replace('-', '').replace('_', '').isalnum():
        parser.error('invalid profile')
    uid = pwd.getpwnam(args.user).pw_uid
    if uid == 0:
        parser.error('service owner must be unprivileged')
    units = ['cointos-health-sidecar.service', 'cointos-messenger.service',
             'cointos-inference.service', f'cointos-scheduler@{args.profile}.service',
             f'cointos@{args.profile}.service']
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            reconcile(args.user, uid, units)
        except (OSError, subprocess.SubprocessError):
            LOG.exception('Availability reconciliation failed; retrying')
        time.sleep(15)


if __name__ == '__main__':
    main()
