"""Tests for the independent CointOS health sidecar."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_events import health_sidecar


class HealthSidecarTests(unittest.TestCase):
    def test_kv_cache_miss_detection_and_watermark(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db_path)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'm1', json.dumps({
                    'location': 'local', 'backend': 'local_cointelprofessional',
                    'instance': 'inst1', 'prompt_tokens': 50000, 'cached_tokens': 49500, 'cache_reuse_ratio': 0.99,
                })),
            )
            conn.commit()
            # Cold baseline captures watermark without alerting on history
            wm, misses = health_sidecar.check_kv_cache_misses(db_path, 0)
            self.assertEqual(wm, 1)
            self.assertEqual(misses, [])

            # Insert a huge KV-cache miss (40k prompt, 10% reuse)
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'm2', json.dumps({
                    'location': 'local', 'backend': 'local_cointelprofessional',
                    'instance': 'inst1', 'prompt_tokens': 40000, 'cached_tokens': 4000, 'cache_reuse_ratio': 0.10,
                })),
            )
            conn.commit()
            conn.close()

            wm2, misses2 = health_sidecar.check_kv_cache_misses(db_path, wm)
            self.assertEqual(wm2, 2)
            self.assertEqual(len(misses2), 1)
            self.assertEqual(misses2[0]['uncached_tokens'], 36000)

    def test_emit_writes_durable_jsonl_and_enforces_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), cooldown_seconds=600.0, dry_run=True)
            with patch.object(sidecar, '_mirror_to_cointos'):
                ev1 = sidecar.emit('service.unresponsive', 'agent-events', 'critical', 'down 65s', {'elapsed_seconds': 65})
                self.assertIsNotNone(ev1)
                # Second emit within cooldown is suppressed
                ev2 = sidecar.emit('service.unresponsive', 'agent-events', 'critical', 'down 95s', {'elapsed_seconds': 95})
                self.assertIsNone(ev2)
            lines = (Path(tmp) / 'events.jsonl').read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])['type'], 'service.unresponsive')

    def test_journal_patterns_match_model_reload_and_compaction_storm(self):
        lines = [
            ('inference.model_reloaded', 'Nov 30 18:00:51 halomit podman: container died abc (name=agent-inference-halogen)'),
            ('inference.compaction_storm', 'Nov 30 17:57:06 halomit agent-inference-halogen: halogen: the engine has not answered PING for 45s: compact_stall +2799'),
        ]
        for expected_type, sample in lines:
            matched = [ev_type for ev_type, _, _, pat in health_sidecar.JOURNAL_RULES if pat.search(sample)]
            self.assertEqual(matched, [expected_type])


if __name__ == '__main__':
    unittest.main()
