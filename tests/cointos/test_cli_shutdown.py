"""A service restart must stop well inside the health sidecar's 60s outage window."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web

from cointos import cli


class ServeShutdown(unittest.TestCase):
    def test_serve_bounds_graceful_shutdown_below_the_health_window(self):
        self.assertLess(cli.SHUTDOWN_TIMEOUT_SECONDS, 60)
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'cointel.json'
            config.write_text(json.dumps({'poll_seconds': 0.25}))
            app = web.Application()
            argv = ['cointos', 'serve', '--root', directory, '--config', str(config), '--port', '4222']
            with patch.object(sys, 'argv', argv), \
                 patch.object(cli, 'application', return_value=app), \
                 patch.object(cli.web, 'run_app') as run_app:
                cli.main()
        self.assertEqual(run_app.call_args.kwargs['shutdown_timeout'], cli.SHUTDOWN_TIMEOUT_SECONDS)


if __name__ == '__main__':
    unittest.main()
