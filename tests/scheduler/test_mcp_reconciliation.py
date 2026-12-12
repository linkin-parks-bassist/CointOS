import unittest
from unittest.mock import patch
from cointos_scheduler import worker

class McpReconciliation(unittest.TestCase):
    station={'directory':'/generated/station with space','mcp':{
        'cointos':{'type':'local','command':['generated'],'environment':{'TOKEN':'generated-secret'}}}}

    def test_startup_waits_for_catalog_without_requiring_optional_failed_servers(self):
        def response(status):
            return {'data':[{'name':'cointos','status':{'status':status}}]}
        for terminal in ('connected','failed','needs_auth'):
            with patch.object(worker,'native',side_effect=[response('connecting'),response(terminal)]) as native, patch.object(worker.time,'sleep'):
                worker.initialize_mcp('generated','secret',self.station)
            self.assertEqual(native.call_count,2)
            self.assertIn('location%5Bdirectory%5D=',native.call_args.args[2])

    def test_required_server_reconnects_while_its_dependency_starts(self):
        failed = {'data': [{'name': 'cointos', 'status': {'status': 'failed'}}]}
        connected = {'data': [{'name': 'cointos', 'status': {'status': 'connected'}}]}
        with patch.object(worker, 'native', side_effect=[failed, None, connected]) as native, \
                patch.object(worker.time, 'sleep'):
            worker.initialize_mcp('generated', 'secret', self.station, required=('cointos',))
        self.assertEqual(native.call_count, 3)
        self.assertIn('/connect?', native.call_args_list[1].args[2])

    def test_required_server_must_connect_before_the_startup_deadline(self):
        unavailable = {'data': [{'name': 'cointos', 'status': {'status': 'failed'}}]}
        clock = [0.0]

        def native_call(*args, **kwargs):
            return unavailable

        with patch.object(worker, 'native', side_effect=native_call) as native, \
                patch.object(worker.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(worker.time, 'sleep',
                             side_effect=lambda seconds: clock.__setitem__(0, clock[0] + max(seconds, 1.0))):
            with self.assertRaisesRegex(ValueError, 'startup deadline'):
                worker.initialize_mcp('generated', 'secret', self.station,
                                      startup_seconds=5, required=('cointos',))
        self.assertTrue(any('/connect?' in call.args[2] for call in native.call_args_list))

    def test_native_config_keeps_timeout_objects_and_disabled_intent(self):
        station={**self.station,'tools':[], 'mcp':{'cointos':{
            **self.station['mcp']['cointos'],'enabled':False,'timeout':{'execution':2147483647}}}}
        config=worker.settings({'station':station,'backend':'fixture'},'generated','secret',{'backends':{'fixture':{}}})
        server=config['mcp']['servers']['cointos']
        self.assertTrue(server['disabled']);self.assertNotIn('enabled',server)
        self.assertEqual(server['timeout'],{'execution':2147483647})

    def test_healthy_catalog_is_not_mutated(self):
        with patch.object(worker,'native',return_value={'data':[{'name':'cointos','status':{'status':'connected'}}]}) as native:
            self.assertEqual(worker.reconcile_mcp('http://generated','password',self.station),[])
        self.assertEqual(native.call_count,1)
        self.assertIn('location%5Bdirectory%5D=%2Fgenerated%2Fstation+with+space',native.call_args.args[2])
        self.assertEqual(native.call_args.kwargs,{'timeout':3})

    def test_missing_registration_is_restored_in_same_scope_only(self):
        with patch.object(worker,'native',side_effect=[{'data':[{'name':'other'}]},None,None,{'data':[{'name':'cointos','status':{'status':'connected'}}]}]) as native:
            self.assertEqual(worker.reconcile_mcp('http://generated','password',self.station),['cointos'])
        calls=native.call_args_list
        self.assertEqual(len(calls),4)
        for call in calls:self.assertIn('location%5Bdirectory%5D=',call.args[2]);self.assertEqual(call.kwargs['timeout'],3)
        self.assertEqual(calls[1].kwargs['method'],'PUT')
        self.assertEqual(calls[1].args[3],{'config':self.station['mcp']['cointos']})
        self.assertIn('/connect?',calls[2].args[2])

    def test_disconnected_existing_registration_reconnects_without_replacement(self):
        with patch.object(worker,'native',side_effect=[{'data':[{'name':'cointos','status':{'status':'disconnected'}}]},None,{'data':[{'name':'cointos','status':{'status':'connected'}}]}]) as native:
            worker.reconcile_mcp('http://generated','password',self.station)
        self.assertEqual(native.call_count,3)
        self.assertNotIn('method',native.call_args_list[1].kwargs)
        self.assertIn('/connect?',native.call_args_list[1].args[2])

    def test_explicit_disabled_server_stays_disabled(self):
        station={**self.station,'mcp':{'cointos':{**self.station['mcp']['cointos'],'enabled':False}}}
        with patch.object(worker,'native',return_value={'data':[]}) as native:
            self.assertEqual(worker.reconcile_mcp('http://generated','password',station),[])
        self.assertEqual(native.call_count,1)

    def test_monitor_reports_only_sanitized_health_transitions(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from cointos_scheduler import store
        with tempfile.TemporaryDirectory() as directory:
            root=store.initialize(Path(directory))
            with store.transaction(root) as db:store.put(db,'instances','fixture',{'id':'fixture'})
            process=Mock();process.poll.return_value=None
            stop=Mock();stop.is_set.side_effect=[False,False,False,True]
            with patch.object(worker,'reconcile_mcp',side_effect=[OSError('private-secret'),OSError('private-secret'),[]]):
                worker.monitor_mcp(process,'generated','secret',self.station,stop,root,'fixture',interval=0)
            with store.connect(root) as db:
                instance=store.require(db,'instances','fixture')
                events=db.execute("SELECT body FROM events WHERE kind='mcp.health'").fetchall()
            self.assertEqual(instance['mcp_health'],{'state':'healthy'})
            self.assertEqual(len(events),2)
            self.assertNotIn('private-secret',str(events))
