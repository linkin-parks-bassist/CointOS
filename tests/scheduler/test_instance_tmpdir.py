"""Tests for short per-instance TMPDIR symlink under XDG_RUNTIME_DIR."""
import os
from pathlib import Path
import socket
import stat
import tempfile
import unittest
from unittest import mock

from cointos_scheduler import worker


class InstanceTmpdirTests(unittest.TestCase):
    def test_long_instance_path_uses_short_0700_symlink_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            xdg = base / 'run'
            xdg.mkdir(mode=0o700)
            # Simulate a 103+ char scheduler instance directory path.
            inst = base / 'state' / 'cointos-scheduler' / 'cointel' / 'instances' / 'event_7e3054403ff2b78ea730fb49202fa60a'
            inst.mkdir(parents=True)
            (inst / 'password').write_text('pw')

            with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': str(xdg)}):
                tmpdir = worker.instance_tmpdir(inst)
                self.assertTrue(tmpdir.is_symlink())
                self.assertEqual(tmpdir.resolve(), (inst / 'tmp').resolve())
                self.assertEqual(stat.S_IMODE(tmpdir.parent.stat().st_mode), 0o700)
                self.assertLess(len(str(tmpdir)), len(str(inst / 'tmp')))

                # Verify Unix domain socket creation with Chrome-length subpath succeeds.
                sock_dir = tmpdir / 'com.google.Chrome.123456'
                sock_dir.mkdir()
                sock_path = str(sock_dir / 'SingletonSocket')
                self.assertLess(len(sock_path.encode()), 108)
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
                    srv.bind(sock_path)

                # Verify worker.environment() wires TMPDIR to the short symlink.
                instance = {'id': 'inst1', 'backend': 'b1', 'station': {'directory': str(base)}}
                config = {'backends': {'b1': {'mode': 'opencode', 'provider': 'p', 'model': 'm'}}}
                env = worker.environment(inst, instance, config)
                self.assertEqual(env['TMPDIR'], str(tmpdir))

                # Cleanup removes the symlink without touching unrelated symlinks.
                worker.cleanup_instance_tmpdir(inst)
                self.assertFalse(tmpdir.exists())
                self.assertFalse(tmpdir.is_symlink())

    def test_sandbox_modes_use_slash_tmp_and_allocate_no_host_alias(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            xdg = base / 'run'
            xdg.mkdir(mode=0o700)
            inst = base / 'state' / 'cointos-scheduler' / 'cointel' / 'instances' / 'event_sandbox_check_1234567890'
            inst.mkdir(parents=True)
            (inst / 'password').write_text('pw')
            config = {'backends': {'b1': {'mode': 'opencode', 'provider': 'p', 'model': 'm'}}}
            for sb in ({'mode': 'bwrap-airgap'}, {'mode': 'container', 'image': 'alpine:latest'}):
                instance = {'id': 'inst_sb', 'backend': 'b1', 'station': {'directory': str(base), 'sandbox': sb}}
                with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': str(xdg)}):
                    env = worker.environment(inst, instance, config)
                self.assertEqual(env['TMPDIR'], '/tmp')
                self.assertFalse((xdg / 'ctmp').exists())

    def test_ensure_private_dir_refuses_symlink_and_foreign_owner_and_long_xdg_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            real = base / 'real'
            real.mkdir(mode=0o755)
            sym = base / 'sym'
            sym.symlink_to(real)
            with mock.patch.object(os, 'chmod') as chmod_mock:
                self.assertFalse(worker._ensure_private_dir(sym))
                chmod_mock.assert_not_called()

            # Foreign-owned directory is rejected without calling chmod.
            fake_stat = mock.MagicMock(st_mode=0o40755, st_uid=os.getuid() + 1)
            with mock.patch.object(os, 'lstat', return_value=fake_stat), mock.patch.object(os, 'chmod') as chmod_mock:
                self.assertFalse(worker._ensure_private_dir(real))
                chmod_mock.assert_not_called()

            # Overly long XDG_RUNTIME_DIR (> 50 bytes when combined with /ctmp/<tag>) falls through.
            long_xdg = base / ('x' * 50)
            long_xdg.mkdir(mode=0o700)
            inst = base / 'state' / 'cointos-scheduler' / 'cointel' / 'instances' / 'event_long_xdg_fallback_check_1234'
            inst.mkdir(parents=True)
            with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': str(long_xdg)}):
                tmpdir = worker.instance_tmpdir(inst)
                try:
                    self.assertLessEqual(len(str(tmpdir).encode('utf-8')), worker._MAX_TMPDIR_BYTES)
                    self.assertFalse(str(tmpdir).startswith(str(long_xdg)))
                finally:
                    worker.cleanup_instance_tmpdir(inst)


if __name__ == '__main__':
    unittest.main()
