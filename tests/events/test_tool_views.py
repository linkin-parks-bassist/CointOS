"""Job receipts stay small independently of retained context and preserve explicit outcomes."""
import json
import unittest
from agent_events import tool_views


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
