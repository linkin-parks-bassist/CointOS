import unittest
from cointos_scheduler import context, worker

class CompactedProjection(unittest.TestCase):
    def test_summary_uses_inherited_events_without_requiring_original_prompt(self):
        request={'id':'generated','text':'original prompt removed by compaction',
                 'context':{'version':1,'instructions':'persistent persona','history':[{'role':'user','content':'retained event'}]}}
        body={'messages':[{'role':'system','content':'Native summary task'}, {'role':'user','content':'native working transcript'}], 'runtime_purpose':'compaction'}
        result=context.for_compaction(body,request)
        self.assertEqual(result['messages'][0],body['messages'][0])
        self.assertEqual(result['messages'][-1],body['messages'][-1])
        self.assertIn('retained event',result['messages'][1]['content'])
        self.assertIn('persistent persona',result['messages'][1]['content'])
        tools=[{'role':'assistant','tool_calls':[{'id':'completed'}]}, {'role':'tool','tool_call_id':'completed','content':'accepted effect'}]
        native={'messages':[{'role':'system','content':'native harness'}, {'role':'user','content':'native summary'}, *tools]}
        projected=context.after_compaction(native,request)
        self.assertEqual(projected['messages'][-2:],tools)
        self.assertEqual(projected['messages'][2]['content'],'native summary')
        self.assertNotIn('retained event',str(projected['messages']))

    def test_native_compaction_model_has_explicit_private_purpose(self):
        value=worker.settings({'backend':'generated','station':{'directory':'/generated','tools':[]}},'http://generated','generated',
                              {'backends':{'generated':{}}})
        self.assertEqual(value['agents']['compaction']['model'],'runtime/compaction')
        self.assertEqual(value['providers']['runtime']['models']['compaction']['body'],{'runtime_purpose':'compaction'})
