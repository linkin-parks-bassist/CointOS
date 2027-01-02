"""Tests for read-only live runtime verification probes."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from cointos import live_probes, storage as dbs


class _StubHTTP:
    def __init__(self, routes: dict[str, tuple[int, dict]]):
        self.routes = routes
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, payload = parent.routes.get(self.path, (404, {'error': 'not found'}))
                if isinstance(payload, bytes):
                    body = payload
                    ctype = 'text/event-stream'
                else:
                    body = json.dumps(payload).encode('utf-8')
                    ctype = 'application/json'
                self.send_response(status)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .001}, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address
        return f'http://{host}:{port}'

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class LiveProbesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='live-probes-')
        self.addCleanup(self.tmp.cleanup)
        self.root = dbs.initialize(Path(self.tmp.name) / 'state')
        self.db_path = self.root / 'events.sqlite3'

    def test_healthy_stack_and_db_invariants_pass(self):
        now = time.time()
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alpha', {'id': 'alpha', 'state': 'active'})
            dbs.put(db, 'identities', 'paused_id', {'id': 'paused_id', 'state': 'paused'})
            dbs.put(db, 'identities', 'gone', {'id': 'gone', 'state': 'deleted'})
            dbs.put(db, 'subscriptions', 'messages.alpha', {
                'id': 'messages.alpha', 'stream': 'agent.messages', 'target': 'alpha', 'enabled': True,
            })
            # Deterministic derived-event cascade rule on the same stream must not count as a duplicate model subscription.
            dbs.put(db, 'subscriptions', 'rule.alpha.emit', {
                'id': 'rule.alpha.emit', 'stream': 'agent.messages', 'target': 'alpha', 'action': 'emit',
                'result_stream': 'derived.stream', 'enabled': True,
            })
            # Held delivery for paused identity is tolerated.
            db.execute(
                "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
                ('evt_held', 'agent.messages', 'message.sent', '{}', 'sys', now - 3600, None, 'op-held', 'fp-held'),
            )
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('d_held', 'evt_held', 'paused_id', 'messages.paused_id', 'pending', None, 'identity is inactive; delivery retained'),
            )
            # Retained delivery for a stopped ephemeral job addressed through an active identity is also intentional.
            dbs.put(db, 'subscriptions', 'job.lifecycle.stopped', {
                'id': 'job.lifecycle.stopped', 'stream': 'agent.lifecycle', 'target': 'alpha',
                'execution': 'event_stopped_job', 'enabled': True,
            })
            db.execute(
                "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
                ('evt_job_held', 'agent.lifecycle', 'job.stopped', '{}', 'sys', now - 3600, None, 'op-job-held', 'fp-job-held'),
            )
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('d_job_held', 'evt_job_held', 'alpha', 'job.lifecycle.stopped', 'pending', None, 'job is explicitly stopped; delivery retained'),
            )

        inf = _StubHTTP({'/v1/models': (200, {'object': 'list', 'data': [{'id': 'generated-model'}]})})
        self.addCleanup(inf.close)
        sched = _StubHTTP({
            '/health': (200, {'ok': True}),
            '/capabilities': (200, {'execution_protocol': 2, 'input_modes': ['inject', 'queue']}),
            '/local-agents/prefill-alarm': (200, {'latched': False, 'prefill_ratio': 0.12, 'work_s': 45.0}),
            '/telemetry': (200, {
                'scheduler': {'chunk_tokens': 32},
                'instances': {
                    'alpha': {'reading': 0, 'decoding': 1, 'executing': 1},
                    'beta': {'reading': 0, 'decoding': 0, 'executing': 0},
                },
            }),
            '/backends': (200, {'local': {'location': 'local', 'url': inf.url, 'available': True}}),
        })
        self.addCleanup(sched.close)
        sse_frame = (
            b'retry: 2000\n\n'
            b'event: host\ndata: {"gpu_busy_percent": 10}\n\n'
            b'data: ' + json.dumps({
                'tau_seconds': 3.0, 'now': now, 'decoding': False, 'prefilling': False,
                'decode_tps': 0.0, 'prefill_tps': 0.0, 'instances': {},
            }).encode('utf-8') + b'\n\n'
        )
        rates_frame = (
            b'data: ' + json.dumps({'at': int(now), 'decode_tps': 0.0, 'prefill_tps': 0.0}).encode('utf-8') + b'\n\n'
        )
        ctrl = _StubHTTP({
            '/health': (200, {'ok': True}),
            '/dashboard/metrics': (200, {'decode_tps': 0.0, 'prefill_tps': 0.0, 'host': {'gpu_busy_percent': 10.0}}),
            '/dashboard/stream': (200, sse_frame),
            '/dashboard/chat/station': (200, {'station': 'desktop'}),
            '/dashboard/chat/rates': (200, rates_frame),
            '/dashboard/data': (200, {
                'now': now,
                'identities': [
                    {'id': 'alpha', 'actual_phase': 'idle'},
                    {'id': 'paused_id', 'desired_state': 'paused', 'actual_phase': 'paused'},
                    {'id': 'gone', 'actual_phase': 'deleted'},
                ],
                'counts': {'sources': {'total': 5, 'enabled': 3, 'healthy': 5, 'unhealthy': 0}},
                'health': {'last_probe_at': now - 10.0, 'alerts': []},
            }),
        })
        self.addCleanup(ctrl.close)

        results = live_probes.run_probes({
            'profile': 'test',
            'controller_url': ctrl.url,
            'controller_token': 'tok',
            'scheduler_url': sched.url,
            'scheduler_token': 'tok',
            'db_path': self.db_path,
            'default_local_backend': 'local',
        })
        self.assertTrue(all(r.ok for r in results), [(r.name, r.ok, r.detail) for r in results])
        names = {r.name for r in results}
        self.assertIn('dashboard.metrics', names)
        self.assertIn('dashboard.stream_live', names)
        self.assertIn('scheduler.single_gpu_phase_authority', names)
        self.assertIn('inference.local', names)
        self.assertIn('db.single_model_subscription_per_stream', names)
        self.assertIn('db.no_deleted_identity_active_traces', names)
        self.assertIn('db.no_stuck_active_deliveries', names)

    def test_db_invariants_catch_duplicates_orphans_and_stuck_deliveries(self):
        now = time.time()
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alpha', {'id': 'alpha', 'state': 'active'})
            dbs.put(db, 'identities', 'gone', {'id': 'gone', 'state': 'deleted'})
            # Duplicate model-facing subscriptions on same stream for alpha.
            dbs.put(db, 'subscriptions', 'sub.1', {'id': 'sub.1', 'stream': 'work', 'target': 'alpha'})
            dbs.put(db, 'subscriptions', 'sub.2', {'id': 'sub.2', 'stream': 'work', 'target': 'alpha'})
            # Orphaned enabled subscription and source for deleted identity.
            dbs.put(db, 'subscriptions', 'messages.gone', {'id': 'messages.gone', 'stream': 'agent.messages', 'target': 'gone'})
            dbs.put(db, 'sources', 'schedule.gone.daily', {'id': 'schedule.gone.daily', 'owner': 'gone', 'enabled': True})
            # Stuck pending delivery for active identity.
            db.execute(
                "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
                ('evt_old', 'work', 'tick', '{}', 'sys', now - 600, None, 'op-old', 'fp-old'),
            )
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('d_stuck', 'evt_old', 'alpha', 'sub.1', 'pending', None, 'connection refused'),
            )

        by_name = {r.name: r for r in live_probes.probe_db_invariants(self.db_path, max_pending_age_seconds=60.0)}
        self.assertFalse(by_name['db.single_model_subscription_per_stream'].ok)
        self.assertFalse(by_name['db.no_deleted_identity_active_traces'].ok)
        self.assertFalse(by_name['db.no_stuck_active_deliveries'].ok)

    def test_uncertain_active_delivery_is_flagged_as_stuck(self):
        now = time.time()
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alpha', {'id': 'alpha', 'state': 'active'})
            db.execute(
                "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
                ('evt_uncertain', 'work', 'tick', '{}', 'sys', now - 600, None, 'op-uncertain', 'fp-uncertain'),
            )
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('d_uncertain', 'evt_uncertain', 'alpha', 'sub.1', 'uncertain', None, 'outbound transport failed'),
            )
        by_name = {r.name: r for r in live_probes.probe_db_invariants(self.db_path, max_pending_age_seconds=60.0)}
        self.assertFalse(by_name['db.no_stuck_active_deliveries'].ok)
        self.assertIn('d_uncertain', by_name['db.no_stuck_active_deliveries'].detail)

    def test_stale_sidecar_and_unhealthy_source_fail_probes(self):
        now = time.time()
        sched = _StubHTTP({
            '/health': (200, {'ok': True}),
            '/capabilities': (200, {'execution_protocol': 2, 'input_modes': ['inject', 'queue']}),
            '/local-agents/prefill-alarm': (200, {'latched': False, 'prefill_ratio': 0.12, 'work_s': 45.0}),
            '/telemetry': (200, {'scheduler': {}}),
            '/backends': (200, {'hosted': {'location': 'hosted'}}),
        })
        self.addCleanup(sched.close)
        ctrl = _StubHTTP({
            '/health': (200, {'ok': True}),
            '/dashboard/data': (200, {
                'now': now,
                'identities': [{'id': 'broken', 'actual_phase': 'failed'}],
                'counts': {'sources': {'total': 5, 'enabled': 3, 'healthy': 4, 'unhealthy': 1}},
                'health': {'last_probe_at': now - 900.0, 'alerts': [{'type': 'memory.high', 'count': 3}]},
            }),
        })
        self.addCleanup(ctrl.close)

        by_name = {
            r.name: r
            for r in live_probes.run_probes({
                'profile': 'test',
                'controller_url': ctrl.url,
                'scheduler_url': sched.url,
                'db_path': self.db_path,
            })
        }
        self.assertFalse(by_name['controller.sources_healthy'].ok)
        self.assertFalse(by_name['sidecar.probe_fresh'].ok)
        self.assertFalse(by_name['sidecar.no_active_alerts'].ok)
        self.assertIn('memory.high(x3)', by_name['sidecar.no_active_alerts'].detail)
        self.assertFalse(by_name['controller.identities_healthy'].ok)

    def test_scheduler_db_invariants_and_telemetry_probes(self):
        from cointos_scheduler import store as sched_store
        sched_root = sched_store.initialize(Path(self.tmp.name) / 'sched')
        sched_db = sched_root / 'state.sqlite3'
        with sched_store.transaction(sched_root) as db:
            sched_store.put(db, 'instances', 'ok_inst', {'id': 'ok_inst', 'state': 'idle'})
            sched_store.put(db, 'instances', 'dead_inst', {'id': 'dead_inst', 'state': 'stopped'})
            sched_store.put(db, 'inference', 'inf_ok', {'id': 'inf_ok', 'instance': 'ok_inst', 'state': 'running'})
        clean = {r.name: r for r in live_probes.probe_scheduler_db_invariants(sched_db)}
        self.assertTrue(clean['scheduler_db.no_crash_looping_instances'].ok)
        self.assertTrue(clean['scheduler_db.no_orphaned_running_inference'].ok)

        with sched_store.transaction(sched_root) as db:
            sched_store.put(db, 'instances', 'loop_inst', {
                'id': 'loop_inst', 'state': 'idle', 'worker_recovery': {'blocked': True},
            })
            sched_store.put(db, 'inference', 'inf_orphan', {
                'id': 'inf_orphan', 'instance': 'dead_inst', 'state': 'running',
            })
        bad = {r.name: r for r in live_probes.probe_scheduler_db_invariants(sched_db)}
        self.assertFalse(bad['scheduler_db.no_crash_looping_instances'].ok)
        self.assertIn('loop_inst', bad['scheduler_db.no_crash_looping_instances'].detail)
        self.assertFalse(bad['scheduler_db.no_orphaned_running_inference'].ok)
        self.assertIn('dead_inst', bad['scheduler_db.no_orphaned_running_inference'].detail)

        now = time.time()
        sched = _StubHTTP({
            '/health': (200, {'ok': True}),
            '/capabilities': (200, {'execution_protocol': 2, 'input_modes': ['inject', 'queue']}),
            '/local-agents/prefill-alarm': (200, {'latched': False, 'prefill_ratio': 0.12, 'work_s': 45.0}),
            '/telemetry': (200, {
                'admission': {'local_agents': {'general_cap': 4, 'exempt_cap': 3, 'active': 1, 'benched': 0, 'overloaded': False}},
                'memory': {'available': True, 'headroom_bytes': 8 * 1024 ** 3},
            }),
            '/backends': (200, {'local': {'location': 'hosted', 'available': True}}),
        })
        self.addCleanup(sched.close)
        ctrl = _StubHTTP({
            '/health': (200, {'ok': True}),
            '/dashboard/data': (200, {
                'now': now, 'identities': [], 'counts': {'sources': {'total': 0, 'healthy': 0, 'unhealthy': 0}},
                'health': {'last_probe_at': now, 'alerts': []},
            }),
        })
        self.addCleanup(ctrl.close)
        by_name = {
            r.name: r
            for r in live_probes.run_probes({
                'profile': 'test', 'controller_url': ctrl.url, 'scheduler_url': sched.url,
                'db_path': self.db_path, 'scheduler_db_path': sched_db,
            })
        }
        self.assertTrue(by_name['scheduler.local_agents'].ok)
        self.assertTrue(by_name['scheduler.memory_headroom'].ok)
        self.assertFalse(by_name['scheduler_db.no_crash_looping_instances'].ok)
        self.assertFalse(by_name['scheduler_db.no_orphaned_running_inference'].ok)

    def test_private_outbound_chat_retained_probe(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'priv', {
                'id': 'priv', 'state': 'active', 'definition': {'privacy': {'diagnostics': False}},
            })
            db.execute(
                "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
                ('evt_in', 'agent.messages', 'message.sent',
                 json.dumps({'to': 'priv', 'text': 'hi'}), 'mailbox:dashboard-chat', 100.0, None, 'op-in', 'fp-in'),
            )
            db.execute(
                "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
                ('evt_out_ok', 'mailbox.dashboard-chat', 'message.sent',
                 json.dumps({'to': 'mailbox:dashboard-chat', 'text': 'reply'}), 'priv', 110.0, 'evt_in', 'op-out1', 'fp-out1'),
            )
        clean = {r.name: r for r in live_probes.probe_db_invariants(self.db_path)}
        self.assertTrue(clean['retention.private_outbound_chat_retained'].ok)

        with dbs.transaction(self.root) as db:
            db.execute(
                "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
                ('evt_out_tomb', 'mailbox.dashboard-chat', 'message.sent',
                 json.dumps({'content_retained': False}), 'priv', 120.0, 'evt_in', 'op-out2', 'fp-out2'),
            )
        bad = {r.name: r for r in live_probes.probe_db_invariants(self.db_path)}
        self.assertFalse(bad['retention.private_outbound_chat_retained'].ok)
        self.assertIn('evt_out_tomb', bad['retention.private_outbound_chat_retained'].detail)

    def test_stale_unhandled_escalation_loop_probe(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'coin', {'id': 'coin', 'state': 'active'})
            dbs.put(db, 'telegram_reply_state', 'coin:evt_ok', {
                'id': 'coin:evt_ok', 'identity': 'coin', 'event_id': 'evt_ok',
                'message_id': 'evt_ok', 'handled_at': None, 'escalation_count': 1,
            })
        clean = {r.name: r for r in live_probes.probe_db_invariants(self.db_path)}
        self.assertTrue(clean['messaging.no_stale_unhandled_user_messages'].ok)

        with dbs.transaction(self.root) as db:
            dbs.put(db, 'telegram_reply_state', 'coin:evt_loop', {
                'id': 'coin:evt_loop', 'identity': 'coin', 'event_id': 'evt_loop',
                'message_id': 'evt_loop', 'handled_at': None, 'escalation_count': 4,
            })
        bad = {r.name: r for r in live_probes.probe_db_invariants(self.db_path)}
        self.assertFalse(bad['messaging.no_stale_unhandled_user_messages'].ok)
        self.assertIn('coin:evt_loop(x4)', bad['messaging.no_stale_unhandled_user_messages'].detail)


if __name__ == '__main__':
    unittest.main()
