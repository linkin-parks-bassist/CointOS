"""Exercise the real plugin transport with fake children and virtual time."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which('node'), 'Node required for plugin transport test')
class OAuthPluginTimeoutTests(unittest.TestCase):
    def test_lock_wait_and_exchange_fit_without_killing_broker(self):
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run([
            'node', '--experimental-vm-modules',
            str(Path(__file__).parent / 'fixtures/oauth_authority_timeout.js'),
            str(root / 'plugins/oauth-authority/index.js'),
        ], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('timeout regression passed', result.stdout)
