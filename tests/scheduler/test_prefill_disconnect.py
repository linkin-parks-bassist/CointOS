import asyncio
from types import SimpleNamespace
import unittest
from cointos_scheduler import service, context

class PrefillDisconnect(unittest.IsolatedAsyncioTestCase):
    def test_compaction_does_not_reintroduce_archived_episode(self):
        body={'messages':[{'role':'system','content':'Summarize.'},
                          {'role':'user','content':'ARCHIVED OLD EPISODE'},
                          {'role':'assistant','content':'OLD RESULT'},
                          {'role':'user','content':'CURRENT EVENT'},
                          {'role':'assistant','content':'CURRENT WORK'}]}
        request={'text':'CURRENT EVENT','context':{'version':1,'instructions':'Agent identity',
                                                 'history':[{'role':'user','content':'Selected history'}]}}
        messages=context.for_compaction(body,request)['messages']
        text=str(messages)
        self.assertNotIn('ARCHIVED',text)
        self.assertNotIn('OLD RESULT',text)
        self.assertIn('CURRENT WORK',text)
        self.assertIn('Selected history',text)
        self.assertEqual(messages[0],body['messages'][0])

    def test_rendered_compaction_keeps_current_tool_effects_without_archives(self):
        body={'messages':[{'role':'system','content':'Summarize.'},
                          {'role':'user','content':'OLD ARCHIVE\nCURRENT EVENT\ntool result: FILE ALREADY WRITTEN'},
                          {'role':'user','content':'Return the summary.'}]}
        request={'text':'CURRENT EVENT','context':{'version':1,'instructions':'Identity','history':[]}}
        text=str(context.for_compaction(body,request)['messages'])
        self.assertNotIn('OLD ARCHIVE',text)
        self.assertIn('FILE ALREADY WRITTEN',text)
        request['context']['preserve_native_history']=True
        self.assertIn('OLD ARCHIVE',str(context.for_compaction(body,request)['messages']))

    async def test_disconnect_cancels_generation_without_waiting_for_first_token(self):
        future=asyncio.get_running_loop().create_future()
        transport=SimpleNamespace(closed=False)
        transport.is_closing=lambda:transport.closed
        request=SimpleNamespace(transport=transport)
        task=asyncio.create_task(service._await_generation(future,request))
        await asyncio.sleep(0)
        transport.closed=True
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task,0.5)
        self.assertTrue(future.cancelled())

    async def test_connected_generation_returns_normally(self):
        future=asyncio.get_running_loop().create_future()
        request=SimpleNamespace(transport=SimpleNamespace(is_closing=lambda:False))
        task=asyncio.create_task(service._await_generation(future,request))
        future.set_result('generated')
        self.assertEqual(await task,'generated')
