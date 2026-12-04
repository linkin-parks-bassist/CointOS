"""Permissive-by-default tools, OpenCode permissions, and bubblewrap forbidden-root masking."""
import pytest
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from cointos_scheduler import confinement, service, worker


def _bwrap_available():
    if not shutil.which('bwrap'):
        return False
    probe = subprocess.run(
        ['bwrap', '--unshare-user', '--unshare-pid', '--dev-bind', '/', '/', '--proc', '/proc', '--', '/bin/true'],
        capture_output=True, text=True,
    )
    return probe.returncode == 0


class PermissiveDefaultsAndMasking(unittest.TestCase):
    def test_validate_station_defaults_tools_and_validates_forbidden_roots(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            personal = root / 'Personal'
            validated = service.validate_station({'directory': str(root), 'forbidden_roots': [str(personal)]})
            self.assertEqual(validated['tools'], ['*'])
            self.assertEqual(validated['forbidden_roots'], [str(personal)])
            narrowed = service.validate_station({'directory': str(root), 'tools': ['read']})
            self.assertEqual(narrowed['tools'], ['read'])
            empty = service.validate_station({'directory': str(root), 'tools': []})
            self.assertEqual(empty['tools'], [])
            with self.assertRaises(ValueError):
                service.validate_station({'directory': str(root), 'forbidden_roots': 'not-a-list'})
            with self.assertRaises(ValueError):
                service.validate_station({'directory': str(root), 'forbidden_roots': ['bad\x00path']})

    def test_worker_settings_permissive_default_and_explicit_narrowing(self):
        cfg = {'backends': {'local': {}}}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            personal = root / 'Personal'
            broad = worker.settings({'backend': 'local', 'station': {'directory': str(root)}}, 'http://rt', 'cred', cfg)
            self.assertEqual(broad['permission']['*'], 'allow')
            self.assertEqual(broad['permission']['external_directory'], 'allow')
            self.assertTrue(all(value for name,value in broad['tools'].items() if name != 'question'))
            self.assertFalse(broad['tools']['question'])
            self.assertEqual(broad['permission']['question'],'deny')

            masked = worker.settings(
                {'backend': 'local', 'station': {'directory': str(root), 'forbidden_roots': [str(personal)]}},
                'http://rt', 'cred', cfg,
            )
            self.assertEqual(masked['permission']['*'], 'allow')
            self.assertEqual(masked['permission']['external_directory']['*'], 'allow')
            self.assertEqual(masked['permission']['external_directory'][str(personal)], 'deny')
            self.assertEqual(masked['permission']['external_directory'][str(personal / '**')], 'deny')

            narrowed = worker.settings(
                {'backend': 'local', 'station': {'directory': str(root), 'tools': ['read'], 'filesystem_roots': [str(root)]}},
                'http://rt', 'cred', cfg,
            )
            self.assertEqual(narrowed['permission']['*'], 'deny')
            self.assertEqual(narrowed['permission']['read'], 'allow')
            self.assertTrue(narrowed['tools']['read'])
            self.assertFalse(narrowed['tools']['shell'])

    def test_runtime_model_label_keeps_existing_model_reference(self):
        instance = {'backend': 'local', 'station': {'directory': '/tmp'}}
        config = {'backends': {'local': {'mode': 'step', 'location': 'local', 'model': 'configured-label'}}}
        display = worker.settings(instance, 'http://rt', 'cred', config, display_model='serving-label')
        self.assertEqual(display['model'], 'runtime/default')
        self.assertEqual(display['providers']['runtime']['name'], 'local')
        self.assertEqual(display['providers']['runtime']['models']['default']['name'], 'serving-label')
        fallback = worker.settings(instance, 'http://rt', 'cred', config)
        self.assertEqual(fallback['providers']['runtime']['models']['default']['name'], 'configured-label')
        named = worker.settings(instance, 'http://rt', 'cred', {**config, 'local_provider_name': 'Strix Halo'})
        self.assertEqual(named['providers']['runtime']['name'], 'Strix Halo')

    def test_bwrap_command_builds_mode_000_ro_mask_and_deduplicates_nested(self):
        if not shutil.which('bwrap'):
            self.skipTest('bwrap binary not installed')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            personal = root / 'Personal'
            nested = personal / 'Sub'
            nested.mkdir(parents=True)
            link = root / 'link_personal'
            link.symlink_to(personal)
            cmd = confinement.bwrap_command([str(link), str(nested)], ['/bin/echo', 'ok'], cwd=root)
            self.assertIn('--unshare-user', cmd)
            self.assertIn('--unshare-pid', cmd)
            self.assertIn('--cap-drop', cmd)
            self.assertIn('--dev-bind', cmd)
            self.assertIn('--proc', cmd)
            self.assertEqual(cmd.count('--tmpfs'), 1)
            idx = cmd.index('--tmpfs')
            self.assertEqual(cmd[idx + 1], str(personal))
            self.assertEqual(cmd[idx + 2:idx + 4], ['--remount-ro', str(personal)])
            self.assertEqual(cmd[-3:], ['--', '/bin/echo', 'ok'])

    @pytest.mark.slow
    @unittest.skipUnless(_bwrap_available(), 'nested bwrap userns unavailable in this sandbox; run on host')
    def test_bwrap_subprocess_allows_home_exec_and_siblings_but_denies_personal_and_symlinks(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td).resolve()
            bin_dir = home / 'bin'
            bin_dir.mkdir()
            tool = bin_dir / 'hello.sh'
            tool.write_text('#!/bin/sh\necho ALLOWED_OK\n')
            tool.chmod(0o755)
            personal = home / 'Personal'
            personal.mkdir()
            secret = personal / 'secret.txt'
            secret.write_text('TOP_SECRET')
            secret_sh = personal / 'secret.sh'
            secret_sh.write_text('#!/bin/sh\necho BAD\n')
            secret_sh.chmod(0o755)
            link_personal = home / 'link_personal'
            link_personal.symlink_to(personal)
            projects = home / 'Projects'
            projects.mkdir()
            link_inside = projects / 'escape'
            link_inside.symlink_to(personal)

            probe = """
import os, subprocess, sys
from pathlib import Path

home, tool, personal, secret, secret_sh, link_p, link_in = [Path(a) for a in sys.argv[1:8]]
assert 'Personal' in os.listdir(home)
assert subprocess.check_output([str(tool)], text=True).strip() == 'ALLOWED_OK'
new_sibling = home / 'FutureDir'
new_sibling.mkdir()
(new_sibling / 'note.txt').write_text('ok')
assert (new_sibling / 'note.txt').read_text() == 'ok'
for target in (secret, link_p / 'secret.txt', link_in / 'secret.txt'):
    try:
        target.read_text()
        raise AssertionError(f'read should be denied: {target}')
    except PermissionError:
        pass
try:
    os.listdir(personal)
    raise AssertionError('listing Personal should be denied')
except PermissionError:
    pass
try:
    (personal / 'x.txt').write_text('nope')
    raise AssertionError('write to Personal should be denied')
except PermissionError:
    pass
try:
    subprocess.check_output([str(secret_sh)])
    raise AssertionError('exec in Personal should be denied')
except PermissionError:
    pass
print('HOST_BWRAP_OK')
"""
            cmd = confinement.bwrap_command(
                [str(personal)],
                [sys.executable, '-c', probe, str(home), str(tool), str(personal), str(secret), str(secret_sh), str(link_personal), str(link_inside)],
                cwd=home,
            )
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), 'HOST_BWRAP_OK')


if __name__ == '__main__':
    unittest.main()
