"""Shared-runtime binding IDs and lost acknowledgements retain one frozen payload."""
import copy
import unittest
from unittest.mock import patch
from cointos import service
from tests.cointos import test_station_rebind as fixtures


class BindingNamespace(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.StationRebind.setUp
    tearDown = fixtures.StationRebind.tearDown
    get = fixtures.StationRebind.get

    async def test_lost_binding_ack_reuses_frozen_payload_after_binding_builder_changes(self):
        runtime = fixtures.BindingRuntime()
        receipts = {}; attempts = []; lose_ack = True
        async def api(state, path, body=None):
            nonlocal lose_ack
            if path.endswith('/binding'):
                attempts.append(copy.deepcopy(body))
                if body['id'] in receipts and receipts[body['id']] != body:
                    raise ValueError('HTTP 400: binding receipt reused with different content')
                receipts[body['id']] = copy.deepcopy(body)
                result = await runtime(state, path, body)
                if lose_ack:
                    lose_ack = False
                    raise ConnectionError('generated acknowledgement lost after committed binding')
                return result
            return await runtime(state, path, body)
        first = {'directory':str(self.workspace),'tools':[],'mcp':{}}
        drift = {'directory':str(self.workspace),'tools':['read'],'mcp':{}}
        body = {'id':'common-operation','backend':'local','station':'old'}
        with patch.object(service,'runtime',api), patch.object(service,'station_binding',return_value=first) as builder:
            with self.assertRaises(ConnectionError):
                await service.change_backend(self.state,'agent',body)
            self.assertEqual(self.get('backend_changes',body['id'])['state'],'applying')
            builds_before_retry = builder.call_count
            builder.return_value = drift
            result = await service.change_backend(self.state,'agent',body)
        self.assertEqual(result['state'],'active')
        self.assertEqual(builder.call_count,builds_before_retry)
        self.assertEqual(attempts,[attempts[0],attempts[0]])
        self.assertEqual(len(receipts),1)
        self.assertEqual(attempts[0]['station'],first)
        self.assertEqual(runtime.instance['session'],'ses_preserved')
        self.assertEqual(self.get('backend_changes',body['id'])['state'],'applied')

    async def test_two_event_roots_share_manual_operation_without_binding_collision(self):
        other = fixtures.StationRebind()
        other.setUp();self.addCleanup(other.tearDown)
        runtime = fixtures.BindingRuntime();receipts = {}
        async def api(state,path,body=None):
            if path.endswith('/binding'):
                if body['id'] in receipts and receipts[body['id']] != body:
                    raise ValueError('HTTP 400: binding receipt reused with different content')
                receipts[body['id']] = copy.deepcopy(body)
            return await runtime(state,path,body)
        with patch.object(service,'runtime',api):
            for state in (self.state,other.state):
                await service.change_backend(state,'agent',{'id':'common-operation','backend':'local','station':'old'})
        self.assertEqual(len(receipts),2)
        self.assertEqual(self.get('backend_changes','common-operation')['state'],'applied')
        self.assertEqual(other.get('backend_changes','common-operation')['state'],'applied')
