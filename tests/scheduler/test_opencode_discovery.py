"""Fast unit tests for OpenCode model discovery and native opencode backend mode."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cointos_scheduler import discovery, model, worker


class OpencodeDiscoveryTests(unittest.TestCase):
    def test_validate_opencode_backend(self):
        model.validate({
            'mode': 'opencode',
            'location': 'hosted',
            'provider': 'github-copilot',
            'model': 'gemini-4-neon',
        })
        with self.assertRaises(ValueError):
            model.validate({'mode': 'opencode', 'location': 'hosted', 'model': 'gemini-4-neon'})
        with self.assertRaises(ValueError):
            model.validate({'mode': 'opencode', 'location': 'hosted', 'provider': 'github-copilot'})

    def test_discover_and_merge_classifies_local_and_hosted_and_skips_self(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / 'opencode'
            fake_bin.write_text('#!/bin/sh\n')
            cfg_home = root / 'config'
            (cfg_home / 'opencode').mkdir(parents=True)
            (cfg_home / 'opencode/opencode.json').write_text(json.dumps({
                'providers': {
                    'Lemonade': {
                        'package': '@opencode/ai/providers/openai-compatible',
                        'settings': {'baseURL': 'http://127.0.0.1:8000/api/v1'},
                        'models': {'Qwen3.8-27B-GGUF': {'name': 'Qwen3.8'}},
                    }
                }
            }))
            fake_out = '\n'.join([
                'cointos/default',
                'github-copilot/gemini-4-neon',
                'opencode-go/deepseek-v4.1-flash',
                'Lemonade/Qwen3.8-27B-GGUF',
            ])
            config = {
                'opencode_discovery': {
                    'binary': str(fake_bin),
                    'xdg_config_home': str(cfg_home),
                    'xdg_data_home': str(root / 'data'),
                },
                'backends': {
                    'local': {'mode': 'step', 'location': 'local', 'adapter': 'cointos_scheduler.control_socket', 'model': 'QFN'},
                },
            }
            fake_proc = type('Proc', (), {'returncode': 0, 'stdout': fake_out})()
            with patch.object(discovery.subprocess, 'run', return_value=fake_proc):
                summary = discovery.merge_discovered(config)

            self.assertEqual(summary['discovered'], 3)
            self.assertNotIn('cointos/default', config['backends'])
            self.assertIn('local', config['backends'])
            self.assertEqual(config['backends']['github-copilot/gemini-4-neon']['location'], 'hosted')
            self.assertEqual(config['backends']['github-copilot/gemini-4-neon']['mode'], 'opencode')
            self.assertEqual(config['backends']['Lemonade/Qwen3.8-27B-GGUF']['location'], 'local')
            self.assertIn('provider_config', config['backends']['Lemonade/Qwen3.8-27B-GGUF'])

    def test_sync_credential_copies_only_selected_provider_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'src.db'
            dst = Path(tmp) / 'dst.db'
            schema = (
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            c1 = sqlite3.connect(str(src))
            c1.execute(schema)
            c1.execute("INSERT INTO credential VALUES ('c1','github-copilot','OAuth','tok1',NULL,NULL,1,1,1)")
            c1.execute("INSERT INTO credential VALUES ('c2','deepseek','API key','tok2',NULL,NULL,1,1,1)")
            c1.commit(); c1.close()

            c2 = sqlite3.connect(str(dst))
            c2.execute(schema)
            c2.commit(); c2.close()

            self.assertTrue(discovery.sync_credential(src, dst, 'github-copilot'))
            c3 = sqlite3.connect(str(dst))
            rows = c3.execute('SELECT integration_id FROM credential').fetchall()
            c3.close()
            self.assertEqual(rows, [('github-copilot',)])

    def test_worker_settings_and_model_spec_for_opencode_mode(self):
        config = {
            'backends': {
                'github-copilot/gemini-4-neon': {
                    'mode': 'opencode',
                    'location': 'hosted',
                    'provider': 'github-copilot',
                    'model': 'gemini-4-neon',
                }
            }
        }
        instance = {
            'backend': 'github-copilot/gemini-4-neon',
            'station': {'directory': '/tmp', 'tools': ['read']},
        }
        cfg = worker.settings(instance, 'http://127.0.0.1:4212', 'cred', config)
        self.assertEqual(cfg['model'], 'github-copilot/gemini-4-neon')
        self.assertNotIn('providers', cfg)
        self.assertEqual(worker.session_model(config, instance), {'providerID': 'github-copilot', 'id': 'gemini-4-neon'})


if __name__ == '__main__':
    unittest.main()
