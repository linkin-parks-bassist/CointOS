"""Fast unit tests for air-gapped bwrap and rootless container sandboxes."""
import unittest
from unittest.mock import patch

from agent_runtime import sandbox


class SandboxTests(unittest.TestCase):
    def test_validate_defaults_and_rejects_host_home_exposure(self):
        v = sandbox.validate({'mode': 'bwrap-airgap'})
        self.assertEqual(v['network'], 'none')
        self.assertEqual(v['mode'], 'bwrap-airgap')
        with self.assertRaises(ValueError):
            sandbox.validate({'mode': 'bwrap-airgap', 'expose_host_home': True})
        with self.assertRaises(ValueError):
            sandbox.validate({'mode': 'container'})  # missing image

    def test_bwrap_airgap_unshares_network_and_hides_home(self):
        with patch.object(sandbox.shutil, 'which', return_value='/usr/bin/bwrap'):
            cmd = sandbox.bwrap_airgap_command(
                {'mode': 'bwrap-airgap', 'network': 'none', 'readonly_workspace': True},
                '/tmp/ws', '/tmp/inst', ['echo', 'hi'],
            )
        self.assertIn('--unshare-net', cmd)
        self.assertIn('--unshare-pid', cmd)
        self.assertIn('--hostname', cmd)
        self.assertIn('sandbox', cmd)
        self.assertIn('--cap-drop', cmd)
        self.assertIn('--tmpfs', cmd)
        self.assertIn('/home', cmd)
        self.assertIn('/workspace', cmd)
        self.assertIn('--ro-bind', cmd)

    def test_container_command_enforces_airgap_and_limits(self):
        with patch.object(sandbox.shutil, 'which', return_value='/usr/bin/podman'):
            cmd = sandbox.container_command(
                {'mode': 'container', 'image': 'ubuntu:24.04', 'network': 'none', 'memory_limit': '1g', 'cpus': 1, 'pids_limit': 128},
                '/tmp/ws', '/tmp/inst', ['opencode', 'serve'],
            )
        self.assertIn('--network=none', cmd)
        self.assertIn('--cap-drop=ALL', cmd)
        self.assertIn('--security-opt=no-new-privileges', cmd)
        self.assertIn('--memory=1g', cmd)
        self.assertIn('--pids-limit=128', cmd)
        self.assertIn('--read-only', cmd)
        self.assertIn('ubuntu:24.04', cmd)

    def test_scrubbed_env_and_tool_mcp_narrowing(self):
        env = sandbox.scrubbed_env({'DISPLAY': ':0', 'SSH_AUTH_SOCK': '/tmp/s', 'USER': 'david', 'HOSTNAME': 'halomit', 'PATH': '/usr/bin'})
        self.assertNotIn('DISPLAY', env)
        self.assertNotIn('SSH_AUTH_SOCK', env)
        self.assertEqual(env['USER'], 'agent')
        self.assertEqual(env['HOSTNAME'], 'sandbox')
        self.assertEqual(env['HOME'], '/tmp/sandbox-home')
        self.assertEqual(sandbox.narrow_tools(['read', 'bash', 'webfetch'], {'allowed_tools': ['read', 'grep']}), ['read'])
        self.assertEqual(sandbox.narrow_mcp({'knowledgetrees': {}, 'agent-events': {}}, {'allow_mcp': ['agent-events']}), {'agent-events': {}})
        self.assertFalse(sandbox.peer_allowed({'mode': 'bwrap-airgap'}, 'cointelpersonal'))
        self.assertTrue(sandbox.peer_allowed({'mode': 'bwrap-airgap', 'allowed_peers': ['user']}, 'user'))


if __name__ == '__main__':
    unittest.main()
