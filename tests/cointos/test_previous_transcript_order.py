"""Regression tests for read_previous_transcript default predecessor selection."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from cointos import service, storage as dbs


class PreviousTranscriptOrderTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_selects_immediate_predecessor_not_lexicographically_max_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(tmp)
            older_path = Path(tmp) / 'older.json'
            newer_path = Path(tmp) / 'newer.json'
            older_path.write_text(json.dumps({'messages': [{'role': 'user', 'content': 'stale older'}]}))
            newer_path.write_text(json.dumps({'messages': [{'role': 'user', 'content': 'immediate predecessor'}]}))
            with dbs.transaction(root) as db:
                dbs.put(db, 'stations', 'st', {'id': 'st', 'directory': tmp})
                dbs.put(db, 'identities', 'coin', {'id': 'coin', 'instance': 'event_0001_current', 'state': 'active', 'station': 'st', 'definition': {}})
                dbs.put(db, 'actors', 'event_0001_current', {'execution': 'event_0001_current', 'identity': 'coin', 'ephemeral': False})
                # Insert lexicographically highest ID first (stale), then lexicographically lower ID later (recent).
                dbs.put(db, 'previous_transcripts', 'event_ffff_stale', {
                    'execution': 'event_ffff_stale', 'identity': 'coin', 'path': str(older_path),
                    'native': False, 'kind': 'persistent',
                })
                dbs.put(db, 'previous_transcripts', 'event_1111_recent', {
                    'execution': 'event_1111_recent', 'identity': 'coin', 'path': str(newer_path),
                    'native': False, 'kind': 'persistent',
                })
            svc = {'root': root, 'config': {}}
            actor = {'execution': 'event_0001_current', 'identity': 'coin', 'ephemeral': False}

            async def fake_runtime(_svc, path, _body=None):
                return {
                    'instance': {'id': 'event_0001_current', 'state': 'running'},
                    'phase': 'running', 'revision': 1, 'requests': [],
                }

            with mock.patch.object(service, 'runtime', side_effect=fake_runtime):
                res = await service.tool(svc, actor, 'read_previous_transcript', {'index': 0})
                self.assertEqual(res['execution'], 'event_1111_recent')

                # Explicit successor link wins even if another record has a higher rowid/retired_at.
                with dbs.transaction(root) as db:
                    dbs.put(db, 'previous_transcripts', 'event_2222_linked', {
                        'execution': 'event_2222_linked', 'identity': 'coin', 'path': str(newer_path),
                        'native': False, 'kind': 'persistent', 'retired_at': 100.0, 'successor': 'event_0001_current',
                    })
                    dbs.put(db, 'previous_transcripts', 'event_3333_other', {
                        'execution': 'event_3333_other', 'identity': 'coin', 'path': str(older_path),
                        'native': False, 'kind': 'persistent', 'retired_at': 999.0, 'successor': 'event_other',
                    })
                res2 = await service.tool(svc, actor, 'read_previous_transcript', {'index': 0})
                self.assertEqual(res2['execution'], 'event_2222_linked')


if __name__ == '__main__':
    unittest.main()
