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


if __name__ == '__main__':
    unittest.main()
