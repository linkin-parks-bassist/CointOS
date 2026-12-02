import contextlib
import tempfile
import unittest

from cointos import execution, storage as dbs


class StubRuntimeAPI:
    """In-memory stub runtime client with idempotent control commands and fault injection."""

    def __init__(self):
        self.executions = {}
        self.calls = []
        self.remote_actions = []
        self.applied_commands = {}
        self.fail_after_apply = set()
        self.status_overrides = {}
        self.status_errors = {}
        self.control_status_overrides = {}

    def add_execution(self, ident, phase='running', revision=1, requests=None):
        self.executions[ident] = {
            'instance': {'id': ident},
            'phase': phase,
            'revision': revision,
            'requests': list(requests or []),
        }

    @staticmethod
    def _operation(service, runtime_id):
        """Map the namespaced runtime command ID back to the CointOS operation the test names."""
        with contextlib.closing(dbs.connect(service['root'])) as db:
            row = db.execute("SELECT id FROM objects WHERE kind='control_intents' AND json_extract(body,'$.runtime_id')=?",
                             (runtime_id,)).fetchone()
        return row[0] if row else runtime_id

    async def __call__(self, service, path, body=None):
        logged = {**body, 'id': self._operation(service, body['id'])} if path.endswith('/control') and body else body
        self.calls.append((path, logged))
        parts = path.split('/')
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'status':
            ident = parts[1]
            if ident in self.status_errors:
                raise self.status_errors[ident]
            if ident in self.status_overrides:
                return self.status_overrides[ident]
            if ident not in self.executions:
                raise LookupError(f'execution {ident} not found')
            state = self.executions[ident]
            return {
                'instance': dict(state['instance']),
                'phase': state['phase'],
                'revision': state['revision'],
                'requests': [dict(r) for r in state['requests']],
            }
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'control':
            ident = parts[1]
            cmd_id = self._operation(service, body['id'])
            action = body['action']
            if ident not in self.executions:
                raise LookupError(f'execution {ident} not found')
            if cmd_id not in self.applied_commands:
                state = self.executions[ident]
                state['revision'] += 1
                phase_map = {'pause': 'paused', 'resume': 'running', 'stop': 'cancelled', 'delete': 'deleted','wait':'waiting','complete':'complete'}
                state['phase'] = phase_map[action]
                if action=='complete':state['instance']['result']=body['result']
                self.remote_actions.append((ident, cmd_id, action))
                status = {
                    'instance': dict(state['instance']),
                    'phase': state['phase'],
                    'revision': state['revision'],
                    'requests': [dict(r) for r in state['requests']],
                }
                self.applied_commands[cmd_id] = {'action': action, 'status': status}
            if cmd_id in self.fail_after_apply:
                self.fail_after_apply.remove(cmd_id)
                raise ConnectionError('lost control acknowledgement')
            status = self.control_status_overrides.get(cmd_id, self.applied_commands[cmd_id]['status'])
            return {'id': cmd_id, 'status': status}
        raise ValueError(f'unexpected stub path: {path}')


class ExecutionControlsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = dbs.initialize(self._tmp.name)
        self.service = {'root': self.root}
        self.api = StubRuntimeAPI()

    def tearDown(self):
        self._tmp.cleanup()

    def _get(self, kind, key):
        with contextlib.closing(dbs.connect(self.root)) as db:
            return dbs.get(db, kind, key)

    async def test_explicit_completion_retries_same_result_after_lost_ack(self):
        self.api.add_execution('child',phase='running')
        self.api.fail_after_apply.add('finish-child')
        with self.assertRaises(ConnectionError):
            await execution.control(self.service,'child','complete','finish-child',self.api,result='Verified whole-job result')
        self.assertEqual(self._get('control_intents','finish-child')['state'],'pending')
        await execution.reconcile_controls(self.service,self.api)
        self.assertEqual(self._get('control_intents','finish-child')['state'],'applied')
        self.assertEqual(self.api.remote_actions,[('child','finish-child','complete')])
        self.assertEqual(self.api.executions['child']['instance']['result'],'Verified whole-job result')
        with self.assertRaisesRegex(ValueError,'different result'):
            await execution.control(self.service,'child','complete','finish-child',self.api,result='Changed result')

    async def test_job_wait_cannot_supersede_explicit_parent_hold(self):
        with dbs.transaction(self.root) as db:
            execution.stage_control(db,self.service,'child','pause','parent-hold','parent')
        with dbs.transaction(self.root) as db:
            with self.assertRaisesRegex(ValueError,'parent hold'):
                execution.stage_control(db,self.service,'child','wait','child-wait')
        self.assertEqual(self._get('control_intents','parent-hold')['state'],'pending')
        self.assertIsNone(self._get('control_intents','child-wait'))
        with dbs.transaction(self.root) as db:
            execution.stage_control(db,self.service,'child','resume','parent-resume','parent')
            execution.stage_control(db,self.service,'child','wait','child-wait')
        self.assertEqual(self._get('control_intents','child-wait')['state'],'pending')
        self.assertEqual(self._get('control_intents','parent-resume')['state'],'pending')

    async def test_snapshot_uses_live_runtime_without_duplicate_cache_or_revision_veto(self):
        self.api.add_execution('exec-1', phase='running', revision=1)
        obs1 = await execution.snapshot(self.service, 'exec-1', self.api)
        self.assertEqual(obs1['revision'], 1)
        # No duplicate runtime_observations persistence.
        self.assertIsNone(self._get('runtime_observations', 'exec-1'))

        self.api.executions['exec-1'].update(phase='idle', revision=3)
        obs3 = await execution.snapshot(self.service, 'exec-1', self.api)
        self.assertEqual(obs3['revision'], 3)

        # Lower revision from live runtime (e.g. after runtime reset/recreate) is accepted, never vetoed by stale cache.
        self.api.executions['exec-1'].update(phase='running', revision=2)
        obs2 = await execution.snapshot(self.service, 'exec-1', self.api)
        self.assertEqual(obs2['revision'], 2)
        self.assertEqual(obs2['phase'], 'running')

        # Status belonging to another execution must still be rejected.
        self.api.status_overrides['exec-1'] = {
            'instance': {'id': 'exec-other'},
            'phase': 'idle',
            'revision': 4,
            'requests': [],
        }
        with self.assertRaisesRegex(ValueError, 'another execution'):
            await execution.snapshot(self.service, 'exec-1', self.api)

    async def test_job_view_ignores_cached_running_when_runtime_request_complete(self):
        cached_job = {'id': 'exec-1', 'request': 'req-1', 'state': 'running', 'parent': 'alice'}
        observed = {
            'instance': {'id': 'exec-1'},
            'phase': 'complete',
            'revision': 5,
            'requests': [{'id': 'req-1', 'state': 'complete'}],
        }
        view = execution.job_view(cached_job, observed)
        self.assertEqual(view['state'], 'complete')
        self.assertEqual(view['state_source'], 'runtime')
        self.assertEqual(view['runtime_revision'], 5)
        self.assertEqual(view['runtime_status'], observed)
        # Cached record itself is not mutated by projection.
        self.assertEqual(cached_job['state'], 'running')

        # Paused runtime phase also overrides cached running.
        paused_obs = {
            'instance': {'id': 'exec-1'},
            'phase': 'paused',
            'revision': 6,
            'requests': [{'id': 'req-1', 'state': 'running'}],
        }
        self.assertEqual(execution.job_view(cached_job, paused_obs)['state'], 'paused')

    async def test_control_lost_ack_retains_pending_and_retry_reuses_command_id(self):
        self.api.add_execution('exec-1', phase='running', revision=1)
        self.api.fail_after_apply.add('cmd-1')

        with self.assertRaises(ConnectionError):
            await execution.control(self.service, 'exec-1', 'pause', 'cmd-1', self.api, identity='alice')

        # Remote action was applied once, but lost ack retains pending intent locally.
        self.assertEqual(self.api.remote_actions, [('exec-1', 'cmd-1', 'pause')])
        pending = self._get('control_intents', 'cmd-1')
        self.assertEqual(pending['state'], 'pending')
        self.assertEqual(pending['id'], 'cmd-1')

        # Reconciling retries with the exact same command id and does not duplicate remote action.
        await execution.reconcile_controls(self.service, self.api)
        self.assertEqual(self.api.remote_actions, [('exec-1', 'cmd-1', 'pause')])
        control_calls = [body for path, body in self.api.calls if path == 'instances/exec-1/control']
        self.assertEqual([{k: b[k] for k in ('id', 'action')} for b in control_calls], [{'id': 'cmd-1', 'action': 'pause'}, {'id': 'cmd-1', 'action': 'pause'}])
        self.assertEqual(control_calls[0]['sequence'], control_calls[1]['sequence'])

        applied = self._get('control_intents', 'cmd-1')
        self.assertEqual(applied['state'], 'applied')
        self.assertEqual(applied['runtime_revision'], 2)

        # Reusing the same operation id with a different command must fail without calling runtime.
        calls_before = len(self.api.calls)
        with self.assertRaisesRegex(ValueError, 'different command'):
            await execution.control(self.service, 'exec-1', 'resume', 'cmd-1', self.api, identity='alice')
        self.assertEqual(len(self.api.calls), calls_before)

    async def test_newer_command_supersedes_older_pending_intent(self):
        self.api.add_execution('exec-1', phase='running', revision=1)
        self.api.add_execution('exec-2', phase='running', revision=1)
        self.api.fail_after_apply.update({'cmd-old', 'cmd-other'})

        with self.assertRaises(ConnectionError):
            await execution.control(self.service, 'exec-1', 'pause', 'cmd-old', self.api)
        with self.assertRaises(ConnectionError):
            await execution.control(self.service, 'exec-2', 'pause', 'cmd-other', self.api)

        # Issuing a newer command for exec-1 supersedes exec-1's pending intent only.
        status = await execution.control(self.service, 'exec-1', 'resume', 'cmd-new', self.api)
        self.assertEqual(status['phase'], 'running')
        self.assertEqual(self._get('control_intents', 'cmd-old')['state'], 'superseded')
        self.assertEqual(self._get('control_intents', 'cmd-new')['state'], 'applied')
        self.assertEqual(self._get('control_intents', 'cmd-other')['state'], 'pending')

        # Reconcile must skip superseded cmd-old and only retry exec-2's pending cmd-other.
        calls_before = len(self.api.calls)
        await execution.reconcile_controls(self.service, self.api)
        retried = self.api.calls[calls_before:]
        self.assertEqual([(p, {k: b[k] for k in ('id', 'action')}) for p, b in retried], [('instances/exec-2/control', {'id': 'cmd-other', 'action': 'pause'})])
        self.assertEqual(self._get('control_intents', 'cmd-old')['state'], 'superseded')
        self.assertEqual(self._get('control_intents', 'cmd-other')['state'], 'applied')

    async def test_ambiguous_runtime_absence_never_guessed_complete(self):
        self.api.add_execution('exec-1', phase='running', revision=2)
        await execution.snapshot(self.service, 'exec-1', self.api)

        # Unreachable runtime raises and never synthesizes complete.
        self.api.status_errors['exec-1'] = ConnectionError('runtime unreachable')
        with self.assertRaises(ConnectionError):
            await execution.snapshot(self.service, 'exec-1', self.api)

        # Missing execution (404/absent) raises and never synthesizes complete.
        with self.assertRaises(LookupError):
            await execution.snapshot(self.service, 'exec-missing', self.api)

        # Non-atomic / empty runtime response is rejected.
        self.api.status_errors.pop('exec-1')
        for bad in (None, {}, {'revision': 3}, {'requests': []}):
            self.api.status_overrides['exec-1'] = bad
            with self.assertRaises(ValueError):
                await execution.snapshot(self.service, 'exec-1', self.api)

        # Request absent from runtime snapshot requests list is never guessed complete.
        job = {'id': 'exec-1', 'request': 'req-missing', 'state': 'running'}
        observed = {
            'instance': {'id': 'exec-1'},
            'phase': 'idle',
            'revision': 3,
            'requests': [{'id': 'req-other', 'state': 'complete'}],
        }
        view = execution.job_view(job, observed)
        self.assertNotIn(view['state'], execution.TERMINAL)
        self.assertEqual(view['state'], 'idle')

    async def test_superseded_intent_cannot_be_reexecuted_or_marked_applied(self):
        self.api.add_execution('exec-1', phase='running', revision=1)
        self.api.fail_after_apply.add('cmd-old')
        with self.assertRaises(ConnectionError):
            await execution.control(self.service, 'exec-1', 'pause', 'cmd-old', self.api)

        await execution.control(self.service, 'exec-1', 'resume', 'cmd-new', self.api)
        self.assertEqual(self._get('control_intents', 'cmd-old')['state'], 'superseded')

        calls_before = len(self.api.calls)
        with self.assertRaises(ValueError):
            await execution.control(self.service, 'exec-1', 'pause', 'cmd-old', self.api)
        self.assertEqual(len(self.api.calls), calls_before)
        self.assertEqual(self._get('control_intents', 'cmd-old')['state'], 'superseded')

    async def test_control_accepts_live_runtime_revision_after_reset(self):
        self.api.add_execution('exec-1', phase='running', revision=5)
        await execution.snapshot(self.service, 'exec-1', self.api)

        self.api.control_status_overrides['cmd-reset'] = {
            'instance': {'id': 'exec-1'},
            'phase': 'paused',
            'revision': 3,
            'requests': [],
        }
        observed = await execution.control(self.service, 'exec-1', 'pause', 'cmd-reset', self.api)
        self.assertEqual(observed['phase'], 'paused')
        self.assertEqual(observed['revision'], 3)
        self.assertEqual(self._get('control_intents', 'cmd-reset')['state'], 'applied')

    async def test_snapshot_rejects_missing_instance_with_value_error(self):
        self.api.status_overrides['exec-1'] = {'revision': 2, 'requests': [], 'phase': 'idle'}
        with self.assertRaises(ValueError):
            await execution.snapshot(self.service, 'exec-1', self.api)


if __name__ == '__main__':
    unittest.main()


def test_completed_work_can_be_reported_under_parent_pause_or_stop(tmp_path):
    from cointos import storage
    root = storage.initialize(tmp_path)
    for hold in ('pause', 'stop'):
        with storage.transaction(root) as db:
            ident = 'child-' + hold
            execution.stage_control(db, {'root': root}, ident, hold, 'parent-' + hold, 'parent')
            result = execution.stage_control(db, {'root': root}, ident, 'complete', 'complete-' + hold,
                                             result='Already completed work')
            assert result['action'] == 'complete'
            assert result['result'] == 'Already completed work'
