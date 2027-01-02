import contextlib
import tempfile
import unittest
from unittest import mock

from cointos_scheduler import execution_status, store


def _make_instance(ident, state='idle', **extra):
    base = {
        'id': ident,
        'backend': 'local',
        'station': {'directory': '/tmp', 'tools': [], 'mcp': {}},
        'state': state,
        'generation': 0,
        'session': f'ses_{ident}',
        'server_url': 'http://127.0.0.1:41001',
        'server_pid': 424242,
        'pid': 424241,
        'process_started': '99999',
        'created_at': 1.0,
    }
    base.update(extra)
    return base


def _make_request(req_id, instance_id, state='queued', **extra):
    base = {
        'id': req_id,
        'instance': instance_id,
        'text': 'hello',
        'mode': 'queue',
        'state': state,
        'created_at': 1.0,
    }
    base.update(extra)
    return base


class ExecutionStatusSnapshotTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = store.initialize(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_requires_existing_instance_and_cleans_up_read_transaction(self):
        with contextlib.closing(store.connect(self.root)) as db:
            self.assertFalse(db.in_transaction)
            with self.assertRaises(KeyError):
                execution_status.snapshot(db, 'missing_run')
            self.assertFalse(db.in_transaction)

    def test_snapshot_shape_filters_requests_and_revision_by_owner(self):
        with store.transaction(self.root) as db:
            inst = _make_instance('run_a', state='idle')
            other = _make_instance('run_b', state='idle')
            store.put(db, 'instances', 'run_a', inst)
            store.put(db, 'instances', 'run_b', other)
            req_a1 = _make_request('req_a1', 'run_a', state='complete')
            req_b1 = _make_request('req_b1', 'run_b', state='running')
            req_a2 = _make_request('req_a2', 'run_a', state='queued')
            store.put(db, 'requests', 'req_a1', req_a1)
            store.put(db, 'requests', 'req_b1', req_b1)
            store.put(db, 'requests', 'req_a2', req_a2)
            # No events for run_a yet, only for run_b
            seq_b1 = store.emit(db, 'run_b', 'instance.created', {'id': 'run_b'})

        with contextlib.closing(store.connect(self.root)) as db:
            snap0 = execution_status.snapshot(db, 'run_a')
            self.assertEqual(set(snap0.keys()), {'instance', 'requests', 'revision', 'phase', 'last_activity_at'})
            self.assertIsNone(snap0['last_activity_at'])
            self.assertEqual(snap0['instance']['session'], 'ses_run_a')
            self.assertEqual(snap0['instance']['server_url'], 'http://127.0.0.1:41001')
            self.assertEqual(snap0['instance']['server_pid'], 424242)
            self.assertEqual([r['id'] for r in snap0['requests']], ['req_a1', 'req_a2'])
            self.assertEqual(snap0['revision'], 0)
            self.assertEqual(snap0['phase'], 'queued')

        with store.transaction(self.root) as db:
            seq_a1 = store.emit(db, 'run_a', 'instance.created', {'id': 'run_a'})
            seq_a2 = store.emit(db, 'run_a', 'request.accepted', {'id': 'req_a2'})
            seq_b2 = store.emit(db, 'run_b', 'output', {'text': 'later'})
            self.assertGreater(seq_b2, seq_a2)
            self.assertGreater(seq_a1, seq_b1)

        with contextlib.closing(store.connect(self.root)) as db:
            snap1 = execution_status.snapshot(db, 'run_a')
            self.assertEqual(snap1['revision'], seq_a2)

    def test_phase_derivation_precedence(self):
        active_reqs = [
            _make_request('r1', 'run_1', state='running'),
            _make_request('r2', 'run_1', state='queued'),
            _make_request('r3', 'run_1', state='interrupted'),
            _make_request('r4', 'run_1', state='failed'),
        ]
        # Instance terminal/paused/exhausted wins over all request states
        for inst_state in ('stopped', 'deleted', 'failed', 'exhausted', 'complete', 'paused'):
            inst = _make_instance('run_1', state=inst_state)
            self.assertEqual(execution_status.derive_phase(inst, active_reqs), inst_state)

        # Exhausted flag wins over idle and paused, but explicit stopped/deleted stays terminal
        self.assertEqual(
            execution_status.derive_phase(_make_instance('run_1', state='idle', exhausted=True), active_reqs),
            'exhausted',
        )
        self.assertEqual(
            execution_status.derive_phase(_make_instance('run_1', state='paused', exhausted=True), active_reqs),
            'exhausted',
        )
        self.assertEqual(
            execution_status.derive_phase(_make_instance('run_1', state='stopped', exhausted=True), active_reqs),
            'stopped',
        )
        self.assertEqual(
            execution_status.derive_phase(_make_instance('run_1', state='deleted', exhausted=True), active_reqs),
            'deleted',
        )

        # An unresolved interrupted/failed turn blocks newer queued turns.
        idle_inst = _make_instance('run_1', state='idle')
        self.assertEqual(execution_status.derive_phase(idle_inst, active_reqs), 'running')
        self.assertEqual(
            execution_status.derive_phase(
                idle_inst,
                [
                    _make_request('r2', 'run_1', state='queued'),
                    _make_request('r3', 'run_1', state='interrupted'),
                    _make_request('r4', 'run_1', state='failed'),
                ],
            ),
            'failed',
        )
        self.assertEqual(
            execution_status.derive_phase(
                idle_inst,
                [
                    _make_request('r3', 'run_1', state='interrupted'),
                    _make_request('r4', 'run_1', state='failed'),
                ],
            ),
            'failed',
        )
        self.assertEqual(
            execution_status.derive_phase(
                idle_inst,
                [
                    _make_request('r1', 'run_1', state='complete'),
                    _make_request('r3', 'run_1', state='interrupted'),
                ],
            ),
            'interrupted',
        )
        self.assertEqual(
            execution_status.derive_phase(
                idle_inst,
                [
                    _make_request('r1', 'run_1', state='complete'),
                    _make_request('r2', 'run_1', state='cancelled'),
                ],
            ),
            'idle',
        )
        self.assertEqual(execution_status.derive_phase(idle_inst, []), 'idle')

    def test_atomic_read_snapshot_without_caller_transaction(self):
        with store.transaction(self.root) as db:
            store.put(db, 'instances', 'run_atomic', _make_instance('run_atomic', state='idle'))
            store.put(db, 'requests', 'req_1', _make_request('req_1', 'run_atomic', state='queued'))
            seq1 = store.emit(db, 'run_atomic', 'request.accepted', {'id': 'req_1'})

        real_metadata = store.request_metadata
        writer_committed = []

        def interleaved_metadata(conn, ident):
            if not writer_committed:
                writer_committed.append(True)
                with store.transaction(self.root) as writer:
                    inst = store.require(writer, 'instances', 'run_atomic')
                    inst['state'] = 'complete'
                    store.put(writer, 'instances', 'run_atomic', inst)
                    req = store.require(writer, 'requests', 'req_1')
                    req['state'] = 'complete'
                    store.put(writer, 'requests', 'req_1', req)
                    store.emit(writer, 'run_atomic', 'instance.complete', {})
            return real_metadata(conn, ident)

        with contextlib.closing(store.connect(self.root)) as reader:
            self.assertFalse(reader.in_transaction)
            with mock.patch.object(store, 'request_metadata', side_effect=interleaved_metadata):
                snap = execution_status.snapshot(reader, 'run_atomic')
            self.assertFalse(reader.in_transaction)
            self.assertEqual(snap['instance']['state'], 'idle')
            self.assertEqual(snap['requests'][0]['state'], 'queued')
            self.assertEqual(snap['revision'], seq1)
            self.assertEqual(snap['phase'], 'queued')

            # Next snapshot sees the committed update atomically
            snap_after = execution_status.snapshot(reader, 'run_atomic')
            self.assertEqual(snap_after['instance']['state'], 'complete')
            self.assertEqual(snap_after['requests'][0]['state'], 'complete')
            self.assertGreater(snap_after['revision'], seq1)
            self.assertEqual(snap_after['phase'], 'complete')

    def test_does_not_commit_or_rollback_caller_owned_write_transaction(self):
        with store.transaction(self.root) as db:
            store.put(db, 'instances', 'run_tx', _make_instance('run_tx', state='idle'))
            seq_initial = store.emit(db, 'run_tx', 'instance.created', {'id': 'run_tx'})

        with contextlib.closing(store.connect(self.root)) as writer,                 contextlib.closing(store.connect(self.root)) as observer:
            writer.execute('BEGIN IMMEDIATE')
            try:
                inst = store.require(writer, 'instances', 'run_tx')
                inst['state'] = 'paused'
                store.put(writer, 'instances', 'run_tx', inst)
                store.put(writer, 'requests', 'req_tx', _make_request('req_tx', 'run_tx', state='queued'))
                seq_uncommitted = store.emit(writer, 'run_tx', 'instance.pause', {'id': 'run_tx'})

                snap_in_tx = execution_status.snapshot(writer, 'run_tx')
                self.assertTrue(writer.in_transaction)
                self.assertEqual(snap_in_tx['instance']['state'], 'paused')
                self.assertEqual(snap_in_tx['phase'], 'paused')
                self.assertEqual(len(snap_in_tx['requests']), 1)
                self.assertEqual(snap_in_tx['revision'], seq_uncommitted)

                # Observer must NOT see uncommitted writes (snapshot did not commit)
                snap_observer = execution_status.snapshot(observer, 'run_tx')
                self.assertEqual(snap_observer['instance']['state'], 'idle')
                self.assertEqual(snap_observer['phase'], 'idle')
                self.assertEqual(snap_observer['requests'], [])
                self.assertEqual(snap_observer['revision'], seq_initial)
            finally:
                writer.rollback()

            # After caller rollback, state remains original
            snap_final = execution_status.snapshot(observer, 'run_tx')
            self.assertEqual(snap_final['instance']['state'], 'idle')
            self.assertEqual(snap_final['requests'], [])
            self.assertEqual(snap_final['revision'], seq_initial)

    def test_reads_do_not_mutate_state_or_infer_success_from_absent_process(self):
        with store.transaction(self.root) as db:
            # PID 99999999 is not a running process; snapshot must not infer idle/complete
            store.put(
                db,
                'instances',
                'run_dead_pid',
                _make_instance('run_dead_pid', state='idle', pid=99999999, process_started='1'),
            )
            store.put(db, 'requests', 'req_run', _make_request('req_run', 'run_dead_pid', state='running'))
            seq = store.emit(db, 'run_dead_pid', 'request.running', {'id': 'req_run'})

        with contextlib.closing(store.connect(self.root)) as db:
            before_records = db.execute('SELECT kind, id, body FROM records ORDER BY kind, id').fetchall()
            before_events = db.execute('SELECT seq, owner, kind, body FROM events ORDER BY seq').fetchall()

            snap = execution_status.snapshot(db, 'run_dead_pid')
            self.assertEqual(snap['phase'], 'running')
            self.assertEqual(snap['instance']['state'], 'idle')
            self.assertEqual(snap['instance']['pid'], 99999999)
            self.assertEqual(snap['requests'][0]['state'], 'running')
            self.assertEqual(snap['revision'], seq)

            after_records = db.execute('SELECT kind, id, body FROM records ORDER BY kind, id').fetchall()
            after_events = db.execute('SELECT seq, owner, kind, body FROM events ORDER BY seq').fetchall()
            self.assertEqual([tuple(r) for r in before_records], [tuple(r) for r in after_records])
            self.assertEqual([tuple(r) for r in before_events], [tuple(r) for r in after_events])

    def test_last_activity_at_tracks_real_activity_and_ignores_non_activity_events(self):
        with store.transaction(self.root) as db:
            store.put(db, 'instances', 'job_act', _make_instance('job_act', state='idle', created_at=1000.0))
            store.put(db, 'requests', 'req_1', _make_request('req_1', 'job_act', state='queued', created_at=1001.0))
            store.emit(db, 'job_act', 'instance.created', {'id': 'job_act'})
            store.emit(db, 'job_act', 'request.accepted', {'id': 'req_1'})
            store.emit(db, 'job_act', 'inference.stalled', {'reason': 'no_native_progress'})
            store.emit(db, 'job_act', 'instance.pause', {'id': 'job_act'})

        with contextlib.closing(store.connect(self.root)) as db:
            self.assertIsNone(execution_status.snapshot(db, 'job_act')['last_activity_at'])

        with store.transaction(self.root) as db:
            store.put(db, 'requests', 'req_1', _make_request('req_1', 'job_act', state='running', created_at=1001.0, admitted_at=1010.0))
        with contextlib.closing(store.connect(self.root)) as db:
            self.assertEqual(execution_status.snapshot(db, 'job_act')['last_activity_at'], 1010.0)

        with store.transaction(self.root) as db:
            store.put(db, 'native_progress', 'job_act', {'at': 1050.5, 'session': 'ses_job_act', 'request': 'req_1'})
        with contextlib.closing(store.connect(self.root)) as db:
            self.assertEqual(execution_status.snapshot(db, 'job_act')['last_activity_at'], 1050.5)

        with store.transaction(self.root) as db:
            db.execute("INSERT INTO events(owner, kind, body, at) VALUES(?, ?, ?, ?)", ('job_act', 'output', '{}', 1100.25))
            db.execute("INSERT INTO events(owner, kind, body, at) VALUES(?, ?, ?, ?)", ('job_act', 'inference.stalled', '{}', 4700.0))
        with contextlib.closing(store.connect(self.root)) as db:
            self.assertEqual(execution_status.snapshot(db, 'job_act')['last_activity_at'], 1100.25)

class StatusContentSeparationTests(unittest.TestCase):
    def test_status_does_not_echo_retained_context_and_read_stays_unchanged(self):
        import json
        with tempfile.TemporaryDirectory() as temp:
            root=store.initialize(temp)
            request=_make_request('input','agent',state='running',admitted_at=12,
                text='SYNTHETIC-CONTENT-'*10000,context={'history':[{'role':'user','content':'OLD-CONTEXT-'*10000}]})
            with store.transaction(root) as db:
                store.put(db,'instances','agent',_make_instance('agent',history={'data':'NATIVE-HISTORY-'*10000}))
                store.put(db,'requests','input',request)
            with contextlib.closing(store.connect(root)) as db:
                snapshot=execution_status.snapshot(db,'agent')
                self.assertEqual(store.require(db,'requests','input'),request)
            self.assertLess(len(json.dumps(snapshot)),2000)
            self.assertEqual(snapshot['phase'],'running')
            self.assertEqual(snapshot['requests'][0]['admitted_at'],12)
            self.assertNotIn('text',snapshot['requests'][0])
            self.assertNotIn('context',snapshot['requests'][0])
            self.assertNotIn('history',snapshot['instance'])


if __name__ == '__main__':
    unittest.main()
