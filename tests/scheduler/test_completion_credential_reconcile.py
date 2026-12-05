"""Completion adopts a worker credential refresh before its process group dies."""
import contextlib
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from cointos_scheduler import discovery, service, store

SCHEMA = (
    'CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
    'value text NOT NULL, connector_id text, method_id text, active integer, '
    'time_created integer NOT NULL, time_updated integer NOT NULL)'
)


class CompletionCredentialReconcile(unittest.IsolatedAsyncioTestCase):
    async def test_complete_adopts_a_strictly_newer_worker_row(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            canonical = root / 'canonical.db'
            worker_db = root / 'worker.db'
            for path in (canonical, worker_db):
                db = sqlite3.connect(str(path))
                db.execute(SCHEMA)
                db.commit()
                db.close()
            for path, value, updated in ((canonical, 'baseline', 10), (worker_db, 'refreshed', 20)):
                db = sqlite3.connect(str(path))
                db.execute("INSERT INTO credential VALUES ('c1','openai','OAuth',?,NULL,NULL,1,1,?)",
                           (value, updated))
                db.commit()
                db.close()
            svc = service.application(root / 'state', {'backends': {
                'fixture': {'mode': 'request', 'location': 'hosted', 'model': 'fixture',
                            'url': 'http://127.0.0.1:1/v1'}}}, 'http://fixture')['service']
            with patch.object(service, 'ensure_worker'):
                service.create(svc, {'id': 'job', 'backend': 'fixture', 'lifetime': 'job',
                                     'completion': 'explicit',
                                     'station': {'directory': temp, 'tools': []}})
            with store.transaction(svc['root']) as db:
                instance = store.require(db, 'instances', 'job')
                instance['credential_sync'] = {
                    **discovery.credential_baseline(canonical, 'openai'),
                    'worker_db': str(worker_db)}
                store.put(db, 'instances', 'job', instance)
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                     start_new_session=True)
            svc['children']['job'] = child
            try:
                await service.control(svc, 'job', 'complete', 'done', result='Generated result.')
                self.assertIsNotNone(child.poll(), 'completion must stop the worker group')
                with contextlib.closing(sqlite3.connect(str(canonical))) as db:
                    value = db.execute("SELECT value FROM credential WHERE id='c1'").fetchone()[0]
                self.assertEqual(value, 'refreshed')
                with contextlib.closing(store.connect(svc['root'])) as db:
                    outcome = store.require(db, 'instances', 'job')['credential_reconcile']
                self.assertTrue(outcome['adopted'])
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=1)
