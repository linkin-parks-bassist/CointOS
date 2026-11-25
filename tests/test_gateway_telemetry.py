import json
import unittest
from unittest.mock import patch
from cointos import gateway,state

class GatewayTelemetry(unittest.TestCase):
    def test_frequent_metrics_exclude_history_and_prompt_payloads(self):
        ledger={'scheduler':{'chunk_tokens':128,'slice_seconds':5},'memory':{'headroom_gb':16,'server':{'used_gb':67,'limit_gb':83}},'model_memory':{'model':{'weights_gb':66,'private':'NOT_METRICS'}},'thoughts':{'id':{'lane':0,'rate':90,'prompt':40000,'generated':128,'text':'NOT_METRICS'*100000}},'system_contexts':{'private':'NOT_METRICS'*100000}}
        with patch.dict(state.L,ledger,clear=True):view=gateway.telemetry_view()
        self.assertLess(len(json.dumps(view)),2000)
        self.assertNotIn('NOT_METRICS',json.dumps(view))
        self.assertEqual(view['thoughts']['id']['rate'],90)
        self.assertEqual(view['memory']['server']['used_gb'],67)
