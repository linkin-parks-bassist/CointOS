"""Host compaction receives bounded grace without disabling native liveness."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cointos_scheduler import engine


class CompactionHealthTests(unittest.TestCase):
    def probe(self,counters,outcomes,config=None,elapsed=120):
        with patch.object(engine,'compact_stalls',side_effect=counters), \
             patch.object(engine.time,'monotonic',side_effect=[0,elapsed]), \
             patch.object(engine.urllib.request,'urlopen',side_effect=outcomes) as request:
            engine.control_health(config or {})
            return [call.kwargs['timeout'] for call in request.call_args_list]

    def test_compaction_can_clear_within_native_watchdog_budget(self):
        response=io.BytesIO(b'{"result":{"ok":true}}')
        self.assertEqual(self.probe([10,11],[TimeoutError(),response]),[120,780])

    def test_no_compaction_or_missing_counter_keeps_short_timeout(self):
        for counters in ([10,10],[None,11],[10,None],[11,10]):
            with self.subTest(counters=counters),self.assertRaises(TimeoutError):
                self.probe(counters,[TimeoutError()])

    def test_grace_is_bounded_even_if_compaction_continues(self):
        with self.assertRaises(TimeoutError):
            self.probe([10,11],[TimeoutError(),TimeoutError()])
        with self.assertRaises(TimeoutError):
            self.probe([10,11],[TimeoutError()],elapsed=900)

    def test_configured_native_budget_and_explicit_override(self):
        config={'environment':{'HALOGEN_ENGINE_WATCHDOG_DEFER_S':'600'}}
        self.assertEqual(self.probe([10,11],[TimeoutError(),io.BytesIO(b'{"result":{"ok":true}}')],config),[120,480])
        config['compaction_health_timeout']=300
        self.assertEqual(self.probe([10,11],[TimeoutError(),io.BytesIO(b'{"result":{"ok":true}}')],config),[120,180])

    def test_explicit_failure_is_not_compaction_grace(self):
        with self.assertRaisesRegex(RuntimeError,'health probe failed'):
            self.probe([10],[io.BytesIO(b'{"result":{"ok":false}}')])
        with self.assertRaises(ConnectionResetError):
            self.probe([10],[ConnectionResetError()])

    def test_counter_read_failure_does_not_disable_watchdog(self):
        with patch.object(engine.Path,'read_text',side_effect=OSError):
            self.assertIsNone(engine.compact_stalls())

    def test_loading_preserves_backoff_until_verified_recovery(self):
        class Stop:
            def __init__(self):self.delays=[]
            def is_set(self):return len(self.delays)==6
            def wait(self,delay):self.delays.append(delay)
        stop=Stop()
        # An exited start, a still-loading start, another exit, verified
        # recovery, and two more exits must reset only at verified recovery.
        outcomes=[RuntimeError(),RuntimeError(),RuntimeError(),None,RuntimeError(),RuntimeError()]
        states=[False,True,False,False,False]
        with tempfile.TemporaryDirectory() as root:
            config=Path(root)/'inference.json'
            config.write_text(json.dumps({'container':'fixture'}))
            with patch('sys.argv',['engine','--config',str(config)]), \
                 patch.object(engine.threading,'Event',return_value=stop), \
                 patch.object(engine.signal,'signal'), \
                 patch.object(engine,'supervise',side_effect=outcomes), \
                 patch.object(engine,'state',side_effect=[{'State':{'Running':s}} for s in states]), \
                 patch.object(engine.subprocess,'run'):
                engine.main()
        self.assertEqual(stop.delays,[3,3,6,3,3,6])
