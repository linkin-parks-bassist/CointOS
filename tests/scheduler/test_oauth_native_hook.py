"""Explicit opt-in native fixture; never uses the user's native data/config."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(os.environ.get('COINTOS_TEST_OPENCODE_BINARY'), 'native binary opt-in required')
class NativeOAuthHookTests(unittest.TestCase):
    def test_partial_refresh_update_is_ignored_full_update_replaces_authorize(self):
        fixture = Path(__file__).parent / 'fixtures/oauth_refresh_hook.js'
        with TemporaryDirectory(prefix='cointos-oauth-native-', dir=os.environ.get('COINTOS_TEST_TMPDIR')) as root:
            root = Path(root)
            config = root / 'opencode.json'
            output = root / 'result.json'
            plugin = root / 'plugin'
            plugin.mkdir()
            (plugin / 'index.js').write_text(fixture.read_text())
            config.write_text(json.dumps({'plugins': [{'package': str(plugin),
                                                       'options': {'output': str(output)}}]}))
            # Do not inherit provider secrets or service connection settings.
            env = {key: os.environ[key] for key in ('PATH', 'LANG', 'LD_LIBRARY_PATH') if key in os.environ}
            env.update(HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'),
                       XDG_DATA_HOME=str(root / 'data'), XDG_STATE_HOME=str(root / 'state'),
                       XDG_CACHE_HOME=str(root / 'cache'), OPENCODE_CONFIG=str(config),
                       OPENCODE_CONFIG_PROJECT_DISABLE='1', OPENCODE_DISABLE_MODELS_FETCH='1',
                       OPENCODE_DISABLE_AUTOUPDATE='1', OPENCODE_DISABLE_CLAUDE_CODE_SKILLS='1')
            result = subprocess.run([os.environ['COINTOS_TEST_OPENCODE_BINARY'], '--standalone', 'models'],
                                    cwd=root, env=env, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace')[-3000:])
            diagnostics = '\n'.join(p.read_text(errors='replace')[-6000:] for p in root.rglob('*.log'))
            self.assertTrue(output.exists(), diagnostics + result.stderr.decode(errors='replace')[-3000:])
            report = json.loads(output.read_text())
            self.assertEqual(report['calls'], {
                'originalAuthorize': 1, 'originalRefresh': 1, 'partialRefresh': 0,
                'fullAuthorize': 1, 'fullRefresh': 1,
            })


if __name__ == '__main__':
    unittest.main()
