"""Job receipts stay small independently of retained context and preserve explicit outcomes."""
import json
import unittest
from cointos import tool_views


class ToolViews(unittest.TestCase):
    def test_receipt_size_does_not_grow_with_private_input_history_or_configuration(self):
        record={'id':'current','origin':'original','parent':'parent','request':'initial','backend':'local','station':'desk',
                'input':{'text':'PRIVATE'},'options':{'instructions':'PRIVATE'},'private_tree':'PRIVATE',
                'runtime_status':None,'state':'waiting'}
        def receipt(size):
            observed={'phase':'waiting','revision':9,'instance':{'id':'current','station':{'environment':{'SECRET':'PRIVATE'*size}}},
                      'requests':[{'id':str(i),'state':'complete','context':{'instructions':'PRIVATE'*size}} for i in range(5)]}
            return tool_views.job(record,observed,subscriptions=[{'id':'subscription','stream':'stream','equals':{'payload.text':'PRIVATE'*size}}])
        small=receipt(1);large=receipt(24000)
        self.assertEqual(small,large);self.assertLess(len(json.dumps(large)),1000)
        self.assertNotIn('PRIVATE',json.dumps(large));self.assertEqual(large['input_counts'],{'complete':5})
        self.assertEqual(large['subscriptions'],['subscription']);self.assertEqual(large['streams'],['stream'])
        self.assertEqual(large['runtime_revision'],9);self.assertEqual(large['current_id'],'current')

    def test_explicit_result_and_latest_control_error_are_preserved_without_trace(self):
        result='Explicit completed result. '*100
        view=tool_views.job({'id':'job','input':{'context':'PRIVATE'}},
            {'phase':'complete','revision':2,'instance':{'id':'job','result':result},'requests':[]},
            controls=[{'id':'old','sequence':1,'state':'applied','result':'PRIVATE'},
                      {'id':'new','sequence':2,'action':'complete','state':'pending','error':'Actual control error','payload':'PRIVATE'}])
        self.assertEqual(view['result'],result);self.assertEqual(view['control']['error'],'Actual control error')
        self.assertNotIn('PRIVATE',json.dumps(view));self.assertNotIn('runtime_status',view)

    def test_activity_fields_reflect_active_long_idle_and_unstarted_jobs(self):
        # Brand-new unstarted job with only created_at reports null truthfully.
        unstarted = tool_views.job(
            {'id': 'job_new', 'origin': 'job_new', 'created_at': 1000.0, 'state': 'queued'},
            {'phase': 'queued', 'revision': 1, 'instance': {'id': 'job_new', 'created_at': 1000.0},
             'requests': [{'id': 'r1', 'state': 'queued', 'created_at': 1001.0}], 'last_activity_at': None},
            now=2000.0,
        )
        self.assertIsNone(unstarted['last_activity_at'])
        self.assertIsNone(unstarted['idle_seconds'])

        # Active running child with recent token/tool activity.
        active = tool_views.job(
            {'id': 'job_active', 'origin': 'job_active', 'created_at': 1000.0},
            {'phase': 'running', 'revision': 5, 'instance': {'id': 'job_active'},
             'requests': [{'id': 'r1', 'state': 'running', 'admitted_at': 1500.0}],
             'activity': {'busy': True, 'doing': 'writing', 'since': 1997.5, 'turn_since': 1500.0},
             'last_activity_at': 1998.0},
            now=2000.0,
        )
        self.assertEqual(active['last_activity_at'], 1998.0)
        self.assertEqual(active['idle_seconds'], 2.0)

        # Running child silent for an hour.
        stalled = tool_views.job(
            {'id': 'job_idle', 'origin': 'job_idle', 'created_at': 1000.0},
            {'phase': 'running', 'revision': 4, 'instance': {'id': 'job_idle'},
             'requests': [{'id': 'r1', 'state': 'running', 'admitted_at': 1200.0}],
             'last_activity_at': 1400.0},
            now=5000.0,
        )
        self.assertEqual(stalled['last_activity_at'], 1400.0)
        self.assertEqual(stalled['idle_seconds'], 3600.0)

        # Future clock skew clamps idle_seconds to 0.0.
        skewed = tool_views.job(
            {'id': 'job_skew', 'origin': 'job_skew'},
            {'phase': 'running', 'revision': 2, 'instance': {'id': 'job_skew'},
             'requests': [], 'last_activity_at': 5005.0},
            now=5000.0,
        )
        self.assertEqual(skewed['idle_seconds'], 0.0)
