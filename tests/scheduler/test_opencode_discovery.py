"""Fast unit tests for OpenCode model discovery and native opencode backend mode."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cointos_scheduler import discovery, model, store, worker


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
                'deepseek/direct-model',
                'inco/direct-model',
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
            self.assertNotIn('deepseek/direct-model', config['backends'])
            self.assertNotIn('inco/direct-model', config['backends'])
            self.assertIn('local', config['backends'])
            self.assertEqual(config['backends']['github-copilot/gemini-4-neon']['location'], 'hosted')
            self.assertEqual(config['backends']['github-copilot/gemini-4-neon']['mode'], 'opencode')
            self.assertEqual(config['backends']['Lemonade/Qwen3.8-27B-GGUF']['location'], 'local')
            self.assertIn('provider_config', config['backends']['Lemonade/Qwen3.8-27B-GGUF'])

            config['opencode_discovery']['include_local'] = False
            with patch.object(discovery.subprocess, 'run', return_value=fake_proc):
                discovery.merge_discovered(config)
            self.assertNotIn('Lemonade/Qwen3.8-27B-GGUF', config['backends'])
            self.assertIn('local', config['backends'])
            self.assertIn('github-copilot/gemini-4-neon', config['backends'])

    def test_discovered_competing_local_is_suppressed_by_resident_large_model(self):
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
                        'settings': {'baseURL': 'http://127.0.0.1:13305/api/v1'},
                        'models': {'Qwen3.8-27B-GGUF': {'name': 'Qwen3.8'}},
                    }
                }
            }))
            fake_out = '\n'.join([
                'github-copilot/gemini-4-neon',
                'Lemonade/Qwen3.8-27B-GGUF',
            ])
            config = {
                'opencode_discovery': {
                    'binary': str(fake_bin),
                    'xdg_config_home': str(cfg_home),
                    'xdg_data_home': str(root / 'data'),
                },
                'backends': {
                    'local': {
                        'mode': 'step', 'location': 'local',
                        'adapter': 'cointos_scheduler.control_socket',
                        'model': 'Qwen3.8-Flash-Next-Halogen',
                        'weights_bytes': 60 * 1024 ** 3,
                    },
                },
            }
            fake_proc = type('Proc', (), {'returncode': 0, 'stdout': fake_out})()
            with patch.object(discovery.subprocess, 'run', return_value=fake_proc):
                summary = discovery.merge_discovered(
                    config, resources=discovery.configured_resources(config['backends']))

            self.assertEqual(summary['discovered'], 1)
            self.assertIn('github-copilot/gemini-4-neon', config['backends'])
            self.assertNotIn('Lemonade/Qwen3.8-27B-GGUF', config['backends'])
            self.assertIn('local', config['backends'])

            # A small resident local model does not suppress the competing local recipe.
            config['backends']['local']['weights_bytes'] = 1024 ** 3
            with patch.object(discovery.subprocess, 'run', return_value=fake_proc):
                summary = discovery.merge_discovered(
                    config, resources=discovery.configured_resources(config['backends']))
            self.assertIn('Lemonade/Qwen3.8-27B-GGUF', config['backends'])
            self.assertEqual(summary['discovered'], 2)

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
            c1.execute("INSERT INTO credential VALUES ('c2','unrelated','API key','tok2',NULL,NULL,1,1,1)")
            c1.commit(); c1.close()

            c2 = sqlite3.connect(str(dst))
            c2.execute(schema)
            c2.commit(); c2.close()

            self.assertTrue(discovery.sync_credential(src, dst, 'github-copilot'))
            c3 = sqlite3.connect(str(dst))
            rows = c3.execute('SELECT integration_id FROM credential').fetchall()
            c3.close()
            self.assertEqual(rows, [('github-copilot',)])

    def test_sync_credential_does_not_clobber_newer_worker_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'src.db'
            dst = Path(tmp) / 'dst.db'
            schema = (
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            for path in (src, dst):
                db = sqlite3.connect(str(path))
                db.execute(schema)
                db.commit()
                db.close()
            src_db = sqlite3.connect(str(src))
            src_db.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','canonical-old',NULL,NULL,1,1,10)")
            src_db.commit()
            src_db.close()
            dst_db = sqlite3.connect(str(dst))
            dst_db.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','worker-new',NULL,NULL,1,1,20)")
            dst_db.commit()
            dst_db.close()

            self.assertFalse(discovery.sync_credential(src, dst, 'openai'))
            check = sqlite3.connect(str(dst))
            value = check.execute("SELECT value FROM credential WHERE id='c1'").fetchone()[0]
            check.close()
            self.assertEqual(value, 'worker-new')

    def test_sync_credential_does_not_merge_a_different_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'src.db'
            dst = Path(tmp) / 'dst.db'
            schema = (
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            for path in (src, dst):
                db = sqlite3.connect(str(path))
                db.execute(schema)
                db.commit()
                db.close()
            src_db = sqlite3.connect(str(src))
            src_db.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','account-one',NULL,NULL,1,1,10)")
            src_db.commit()
            src_db.close()
            dst_db = sqlite3.connect(str(dst))
            dst_db.execute("INSERT INTO credential VALUES ('c2','openai','OAuth','account-two',NULL,NULL,1,1,20)")
            dst_db.commit()
            dst_db.close()

            with self.assertRaises(discovery.CredentialAccountMismatch):
                discovery.sync_credential(src, dst, 'openai')
            check = sqlite3.connect(str(dst))
            rows = check.execute("SELECT id FROM credential").fetchall()
            check.close()
            self.assertEqual(rows, [('c2',)])

    def test_sync_credential_does_not_clobber_a_racing_native_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'src.db'
            dst = Path(tmp) / 'dst.db'
            schema = (
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            for path in (src, dst):
                db = sqlite3.connect(str(path))
                db.execute(schema)
                db.commit()
                db.close()
            src_db = sqlite3.connect(str(src))
            src_db.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','canonical-old',NULL,NULL,1,1,10)")
            src_db.commit()
            src_db.close()
            dst_db = sqlite3.connect(str(dst))
            dst_db.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','worker-old',NULL,NULL,1,1,10)")
            dst_db.commit()
            dst_db.close()

            original = discovery._credential_rows

            def racing_read(path, provider, credential_id=None):
                rows = original(path, provider, credential_id)
                if Path(path) == src:
                    racer = sqlite3.connect(str(dst))
                    racer.execute(
                        "UPDATE credential SET value='native-racing', time_updated=30 WHERE id='c1'"
                    )
                    racer.commit()
                    racer.close()
                return rows

            with patch.object(discovery, '_credential_rows', side_effect=racing_read):
                self.assertFalse(discovery.sync_credential(src, dst, 'openai'))

            check = sqlite3.connect(str(dst))
            value = check.execute("SELECT value FROM credential WHERE id='c1'").fetchone()[0]
            check.close()
            self.assertEqual(value, 'native-racing')

    def test_reconcile_adopts_worker_refresh_when_canonical_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            canonical = Path(tmp) / 'canonical.db'
            worker = Path(tmp) / 'worker.db'
            schema = (
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            for path in (canonical, worker):
                db = sqlite3.connect(str(path))
                db.execute(schema)
                db.commit()
                db.close()
            canon = sqlite3.connect(str(canonical))
            canon.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','baseline',NULL,NULL,1,1,10)")
            canon.commit()
            canon.close()
            work = sqlite3.connect(str(worker))
            work.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','refreshed',NULL,NULL,1,1,20)")
            work.commit()
            work.close()

            baseline = discovery.credential_baseline(canonical, 'openai')
            outcome = discovery.reconcile_credential(canonical, worker, 'openai', baseline)

            self.assertTrue(outcome['adopted'])
            check = sqlite3.connect(str(canonical))
            value, updated = check.execute("SELECT value, time_updated FROM credential WHERE id='c1'").fetchone()
            check.close()
            self.assertEqual(value, 'refreshed')
            self.assertEqual(updated, 20)

    def test_reconcile_refuses_when_canonical_advanced(self):
        with tempfile.TemporaryDirectory() as tmp:
            canonical = Path(tmp) / 'canonical.db'
            worker = Path(tmp) / 'worker.db'
            schema = (
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            for path in (canonical, worker):
                db = sqlite3.connect(str(path))
                db.execute(schema)
                db.commit()
                db.close()
            canon = sqlite3.connect(str(canonical))
            canon.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','baseline',NULL,NULL,1,1,10)")
            canon.commit()
            canon.close()
            work = sqlite3.connect(str(worker))
            work.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','worker-fork',NULL,NULL,1,1,20)")
            work.commit()
            work.close()
            baseline = discovery.credential_baseline(canonical, 'openai')

            canon = sqlite3.connect(str(canonical))
            canon.execute("UPDATE credential SET value='canonical-winner', time_updated=30 WHERE id='c1'")
            canon.commit()
            canon.close()

            outcome = discovery.reconcile_credential(canonical, worker, 'openai', baseline)

            self.assertFalse(outcome['adopted'])
            self.assertEqual(outcome['reason'], 'canonical-advanced')
            check = sqlite3.connect(str(canonical))
            value = check.execute("SELECT value FROM credential WHERE id='c1'").fetchone()[0]
            check.close()
            self.assertEqual(value, 'canonical-winner')

    def test_reconcile_adopts_worker_refresh_newer_than_advanced_canonical(self):
        with tempfile.TemporaryDirectory() as tmp:
            canonical = Path(tmp) / 'canonical.db'
            worker = Path(tmp) / 'worker.db'
            schema = (
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            for path in (canonical, worker):
                db = sqlite3.connect(str(path))
                db.execute(schema)
                db.commit()
                db.close()
            canon = sqlite3.connect(str(canonical))
            canon.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','baseline',NULL,NULL,1,1,10)")
            canon.commit()
            canon.close()
            work = sqlite3.connect(str(worker))
            work.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','worker-later',NULL,NULL,1,1,40)")
            work.commit()
            work.close()
            baseline = discovery.credential_baseline(canonical, 'openai')

            canon = sqlite3.connect(str(canonical))
            canon.execute("UPDATE credential SET value='canonical-winner', time_updated=30 WHERE id='c1'")
            canon.commit()
            canon.close()

            outcome = discovery.reconcile_credential(canonical, worker, 'openai', baseline)

            self.assertTrue(outcome['adopted'])
            self.assertEqual(outcome['reason'], 'worker-refreshed')
            check = sqlite3.connect(str(canonical))
            value, updated = check.execute("SELECT value, time_updated FROM credential WHERE id='c1'").fetchone()
            check.close()
            self.assertEqual(value, 'worker-later')
            self.assertEqual(updated, 40)

    def test_reconcile_ignores_unchanged_or_older_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            canonical = Path(tmp) / 'canonical.db'
            worker = Path(tmp) / 'worker.db'
            schema = (
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            for path in (canonical, worker):
                db = sqlite3.connect(str(path))
                db.execute(schema)
                db.commit()
                db.close()
            canon = sqlite3.connect(str(canonical))
            canon.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','baseline',NULL,NULL,1,1,10)")
            canon.commit()
            canon.close()
            work = sqlite3.connect(str(worker))
            work.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','baseline',NULL,NULL,1,1,10)")
            work.commit()
            work.close()

            baseline = discovery.credential_baseline(canonical, 'openai')
            outcome = discovery.reconcile_credential(canonical, worker, 'openai', baseline)

            self.assertFalse(outcome['adopted'])
            self.assertEqual(outcome['reason'], 'worker-not-newer')

    def test_worker_reconcile_publishes_stopped_worker_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(Path(tmp) / 'root')
            canonical = Path(tmp) / 'canonical.db'
            worker_db = Path(tmp) / 'worker.db'
            schema = (
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            for path in (canonical, worker_db):
                db = sqlite3.connect(str(path))
                db.execute(schema)
                db.commit()
                db.close()
            canon = sqlite3.connect(str(canonical))
            canon.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','baseline',NULL,NULL,1,1,10)")
            canon.commit()
            canon.close()
            work = sqlite3.connect(str(worker_db))
            work.execute("INSERT INTO credential VALUES ('c1','openai','OAuth','refreshed',NULL,NULL,1,1,20)")
            work.commit()
            work.close()
            baseline = discovery.credential_baseline(canonical, 'openai')
            with store.transaction(root) as db:
                store.put(db, 'instances', 'i1', {
                    'id': 'i1',
                    'credential_sync': {**baseline, 'worker_db': str(worker_db)},
                })

            worker._reconcile_credentials(root, 'i1')

            check = sqlite3.connect(str(canonical))
            value = check.execute("SELECT value FROM credential WHERE id='c1'").fetchone()[0]
            check.close()
            self.assertEqual(value, 'refreshed')
            with store.connect(root) as db:
                outcome = store.require(db, 'instances', 'i1')['credential_reconcile']
            self.assertTrue(outcome['adopted'])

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

    def test_discover_filters_copilot_models_to_opencode_integrator_catalog(self):
        import io
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / 'opencode'
            fake_bin.write_text('#!/bin/sh\n')
            data_home = root / 'data'
            db_path = data_home / 'opencode/opencode.db'
            db_path.parent.mkdir(parents=True)
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                'value text NOT NULL, connector_id text, method_id text, active integer, '
                'time_created integer NOT NULL, time_updated integer NOT NULL)'
            )
            conn.execute(
                "INSERT INTO credential VALUES ('c1','github-copilot','OAuth',?,NULL,NULL,1,1,10)",
                (json.dumps({'type': 'oauth', 'refresh': 'tok-secret', 'access': 'tok-secret'}),),
            )
            conn.commit()
            conn.close()

            fake_out = '\n'.join([
                'github-copilot/gpt-5.4-nano',
                'github-copilot/claude-fable-5',
                'github-copilot/mai-code-2-flash',
                'github-copilot/gemini-4-neon',
                'github-copilot/unconfigured-model',
                'opencode-go/deepseek-v4.1-flash',
            ])
            config = {
                'opencode_discovery': {
                    'binary': str(fake_bin),
                    'xdg_config_home': str(root / 'config'),
                    'xdg_data_home': str(data_home),
                },
                'backends': {},
            }
            fake_proc = type('Proc', (), {'returncode': 0, 'stdout': fake_out})()
            captured = {}

            class FakeOpener:
                def open(self, req, timeout=None):
                    captured['url'] = req.full_url
                    captured['headers'] = {k.lower(): v for k, v in req.header_items()}
                    captured['timeout'] = timeout
                    payload = json.dumps({'data': [
                        {'id': 'mai-code-2-flash', 'policy': {'state': 'enabled'}},
                        {'id': 'gemini-4-neon', 'policy': None},
                        {'id': 'unconfigured-model', 'policy': {'state': 'unconfigured'}},
                    ]}).encode('utf-8')
                    return io.BytesIO(payload)

            with patch.object(discovery.subprocess, 'run', return_value=fake_proc), \
                 patch.object(discovery, 'build_opener', return_value=FakeOpener()):
                summary = discovery.merge_discovered(config)

            self.assertEqual(captured['url'], discovery.COPILOT_MODELS_URL)
            self.assertEqual(captured['headers']['copilot-integration-id'], 'opencode')
            self.assertEqual(captured['headers']['authorization'], 'Bearer tok-secret')
            self.assertIn('github-copilot/mai-code-2-flash', config['backends'])
            self.assertIn('github-copilot/gemini-4-neon', config['backends'])
            self.assertIn('opencode-go/deepseek-v4.1-flash', config['backends'])
            self.assertNotIn('github-copilot/gpt-5.4-nano', config['backends'])
            self.assertNotIn('github-copilot/claude-fable-5', config['backends'])
            self.assertNotIn('github-copilot/unconfigured-model', config['backends'])
            self.assertEqual(summary['discovered'], 3)

            # Live check failures fail open instead of wiping discovered Copilot backends.
            class FailingOpener:
                def open(self, req, timeout=None):
                    raise OSError('offline')

            with patch.object(discovery.subprocess, 'run', return_value=fake_proc), \
                 patch.object(discovery, 'build_opener', return_value=FailingOpener()):
                discovery.merge_discovered(config)
            self.assertIn('github-copilot/gpt-5.4-nano', config['backends'])
            self.assertIn('github-copilot/mai-code-2-flash', config['backends'])

            # Explicit opt-out skips the live integrator query.
            config['opencode_discovery']['verify_copilot_models'] = False
            with patch.object(discovery.subprocess, 'run', return_value=fake_proc), \
                 patch.object(discovery, 'copilot_integrator_models') as probe:
                discovery.merge_discovered(config)
            probe.assert_not_called()
            self.assertIn('github-copilot/gpt-5.4-nano', config['backends'])


if __name__ == '__main__':
    unittest.main()
