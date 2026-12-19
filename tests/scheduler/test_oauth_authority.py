import io
import json
import multiprocessing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cointos_scheduler import oauth_authority
from cointos_scheduler.oauth_authority import Authority, AuthorityError, METHOD, main


def credential(refresh='fake-refresh-0', *, expires=1, client='fake-client'):
    return {'type': 'oauth', 'methodID': METHOD, 'refresh': refresh,
            'access': 'fake-access-' + refresh, 'expires': expires,
            'metadata': {'clientID': client, 'scopes': ['resource.invoke']}}


def _concurrent_refresh(path, count, results, ready):
    def exchange(current):
        with count.get_lock():
            count.value += 1
        return credential('fake-refresh-1', expires=1e15)
    try:
        ready.wait(timeout=5)
        # Keep all eight contenders on the real file lock, with shorter retry ticks.
        clock = SimpleNamespace(time=time.time, monotonic=time.monotonic,
                                sleep=lambda delay: time.sleep(min(delay, .001)))
        with patch.object(oauth_authority, 'time', clock):
            results.put(Authority(path).refresh(credential(), exchange=exchange))
    except Exception as error:
        results.put(str(error))


def _crash_refresh(path):
    Authority(path).refresh(credential(), exchange=lambda current: os._exit(23))


class OAuthAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'authority.db'
        self.authority = Authority(self.path)
        self.enrollment = self.authority.enroll('account-a', credential())

    def test_multiple_processes_redeem_once_and_return_same_generation(self):
        ctx = multiprocessing.get_context('fork')
        count, results = ctx.Value('i', 0), ctx.Queue()
        ready = ctx.Barrier(8)
        processes = [ctx.Process(target=_concurrent_refresh, args=(str(self.path), count, results, ready))
                     for _ in range(8)]
        for process in processes:
            process.start()
        for process in processes:
            process.join(10)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(count.value, 1)
        for _ in processes:
            self.assertEqual(results.get(timeout=1), credential('fake-refresh-1', expires=1e15))

    def test_stale_cache_uses_current_authority_not_caller_refresh(self):
        newer = self.authority.refresh(credential(), exchange=lambda _: credential('new', expires=1e15))
        self.assertEqual(self.authority.refresh(credential(), exchange=lambda _: self.fail('redeemed stale')), newer)

    def test_unknown_account_or_client_is_not_implicitly_enrolled(self):
        for cached in (credential('unknown'), credential(client='other-client')):
            with self.assertRaisesRegex(AuthorityError, 'unenrolled-token-family'):
                self.authority.refresh(cached, exchange=lambda _: self.fail('network'))

    def test_relogin_retires_old_cache_and_requires_enrollment_cas(self):
        with self.assertRaisesRegex(AuthorityError, 'enrollment-cas-conflict'):
            self.authority.enroll('account-a', credential('new-login'))
        self.authority.enroll('account-a', credential('new-login', expires=1e15),
                              expected_epoch=self.enrollment['epoch'], expected_generation=0)
        with self.assertRaisesRegex(AuthorityError, 'retired-account-epoch'):
            self.authority.refresh(credential())

    def test_crash_after_durable_marker_never_retries_redemption(self):
        process = multiprocessing.get_context('fork').Process(target=_crash_refresh, args=(str(self.path),))
        process.start()
        process.join(5)
        self.assertEqual(process.exitcode, 23)
        with self.assertRaisesRegex(AuthorityError, 'refresh-outcome-unknown'):
            Authority(self.path).refresh(credential(), exchange=lambda _: self.fail('retried'))

    def test_transport_error_does_not_leak_secret_or_retry(self):
        def exchange(_):
            raise RuntimeError('SECRET-IN-EXCEPTION')
        with self.assertRaisesRegex(AuthorityError, '^refresh-outcome-unknown-reenroll$'):
            self.authority.refresh(credential(), exchange=exchange)
        with self.assertRaisesRegex(AuthorityError, 'refresh-outcome-unknown'):
            self.authority.refresh(credential(), exchange=lambda _: self.fail('retried'))

    def test_enrollment_during_network_fences_old_publication(self):
        def exchange(_):
            self.authority.enroll('account-a', credential('new-login', expires=1e15),
                                  expected_epoch=self.enrollment['epoch'], expected_generation=0)
            return credential('old-result', expires=1e15)
        with self.assertRaisesRegex(AuthorityError, 'refresh-publication-cas-conflict'):
            self.authority.refresh(credential(), exchange=exchange)
        self.assertEqual(self.authority.refresh(credential('new-login', expires=1e15))['refresh'], 'new-login')

    def test_account_lineages_cannot_cross(self):
        self.authority.enroll('account-b', credential('b', expires=1e15))
        self.assertEqual(self.authority.refresh(credential('b'))['refresh'], 'b')
        with self.assertRaisesRegex(AuthorityError, 'already-enrolled'):
            self.authority.enroll('account-c', credential('b'))

    def test_invalid_refresh_result_is_ambiguous_and_blocks_retry(self):
        for result in ({}, credential('new', expires=1), credential('new', expires=1e15, client='wrong')):
            with self.subTest(result=result):
                with TemporaryDirectory() as directory:
                    authority = Authority(Path(directory) / 'a.db')
                    authority.enroll('a', credential())
                    with self.assertRaises(AuthorityError):
                        authority.refresh(credential(), exchange=lambda _: result)
                    with self.assertRaisesRegex(AuthorityError, 'refresh-outcome-unknown'):
                        authority.refresh(credential(), exchange=lambda _: self.fail('retried'))

    def test_lock_wait_is_bounded(self):
        with self.authority._lock(1):
            with self.assertRaisesRegex(AuthorityError, 'authority-busy'):
                self.authority.refresh(credential(), lock_timeout=.01)

    def test_insecure_directory_refused(self):
        directory = Path(self.tmp.name) / 'public'
        directory.mkdir(mode=0o755)
        directory.chmod(0o755)
        with self.assertRaisesRegex(AuthorityError, 'not-private'):
            Authority(directory / 'a.db')

    def test_cli_error_is_secret_free(self):
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(credential('SECRET')).encode()))
        with patch.multiple(sys, argv=['broker', '--database', str(self.path), 'refresh'],
                            stdin=stdin, stdout=io.StringIO(), stderr=io.StringIO()):
            self.assertEqual(main(), 1)
            self.assertEqual(sys.stdout.getvalue(), '')
            self.assertEqual(sys.stderr.getvalue(), 'unenrolled-token-family\n')


if __name__ == '__main__':
    unittest.main()
