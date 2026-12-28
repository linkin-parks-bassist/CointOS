"""The actual frontend keeps a safe prefix while the prompt's final tokens change."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from cointos_scheduler import halogen_control


class PromptGuard(unittest.IsolatedAsyncioTestCase):
    async def test_tail_pins_never_replace_safe_prompt_pin(self):
        class Engine:
            def __init__(self):
                self.info={'ctx':1000,'version':'generated'}
                self.slots=asyncio.Semaphore(1)
                self.handles={};self.current=[];self.w=None
            async def _ensure(self):pass
            async def release(self,handle):self.handles.pop(handle,None)
            async def generate(self,ids,maximum,stops,**kw):
                candidates=[self.current,*self.handles.values()]
                cached=max((len(t) for t in candidates if ids[:len(t)]==t),default=0)
                await kw['progress'].put({'cache':cached})
                await asyncio.sleep(0)
                if not maximum and cached:
                    for pos, ms in [(cached, 0), (cached+12, 100), (cached+12, 100), (cached+32, 200)]:
                        await kw['progress'].put({'cache':cached,'processed':pos,'time_ms':ms})
                        await asyncio.sleep(0)
                self_test.assertEqual(kw['keep_end'],bool(maximum))
                new=[999] if maximum else []
                self.current=[*ids,*new];self.handles[kw['keep']]=self.current
                for token in new:yield token,None,None
                yield None,{'reason':'eos' if maximum else 'length','kept':len(self.current),
                            'decode_ms':1,'prefill_ms':1},None
        routes={}
        class App:
            def post(self,path):
                def register(fn):routes[path]=fn;return fn
                return register
        class Request:
            def __init__(self,body):self.body=body
            async def json(self):return self.body
        self_test=self
        engine=Engine()
        api=SimpleNamespace(**{key:lambda *a,**kw:None for key in
            ('shield_messages','shield_kwargs','tokenize_offsets','textify_pad_mentions','token_bytes')})
        tokenizer=SimpleNamespace(eos_token_id=1,convert_tokens_to_ids=lambda _:2)
        with patch.object(halogen_control,'sys',SimpleNamespace(modules={'__main__':api})),patch.dict('sys.modules',{'fastapi':SimpleNamespace(Request=Request)}):
            halogen_control.install(App(),tokenizer,engine)
        async def call(op,**body):
            reply=await routes['/control'](Request({'op':op,**body}))
            self.assertNotIn('error',reply)
            return reply['result']
        self.assertTrue((await call('info'))['prompt_guard'])
        self.assertTrue((await call('info'))['prefill_stream'])
        await call('select',lane=0,owner='generated')
        original=list(range(100))
        await call('prefill',lane=0,tokens=original[:68],held=0,max_input_tokens=1024,keep_prefix=True)
        responses = SimpleNamespace(StreamingResponse=lambda events, media_type: events)
        with patch.dict('sys.modules', {'fastapi.responses': responses}):
            stream = await routes['/control'](Request(dict(op='prefill', stream=True,
                lane=0,tokens=original,held=68,max_input_tokens=1024,keep_prefix=False)))
            frames = [json.loads(line) async for line in stream]
        self.assertEqual([f['stream']['prefill_reading'] for f in frames[:-1]], [120, 200])
        self.assertEqual([f['stream']['prefill_tokens'] for f in frames[:-1]], [12, 20])
        self.assertEqual(frames[-1]['result']['prefill_tokens'], 32)
        await call('think',lane=0,tokens=original,held=100,max_new=1,max_input_tokens=1024)
        # An incoming event replaces four generation-prompt tokens. The generated
        # tail and full old prompt cannot be selected, but the safe pin still can.
        following=original[:96]+[777]*8
        selected=await call('select',lane=0,owner='generated',tokens=following)
        self.assertEqual(selected['tokens'],original[:68])
        result=await call('prefill',lane=0,tokens=following,held=68,max_input_tokens=1024,keep_prefix=False)
        self.assertEqual(result['prefill_tokens'],36)
        self.assertIn(original[:68],engine.handles.values())
        self.assertEqual(len(engine.handles),2)

    async def test_diverged_prompt_releases_stale_prompt_and_tail_pins_on_select(self):
        class Engine:
            def __init__(self):
                self.info={'ctx':1000,'version':'generated'}
                self.slots=asyncio.Semaphore(1)
                self.handles={};self.released=[];self.current=[];self.w=None
            async def _ensure(self):pass
            async def release(self,handle):
                self.released.append(handle)
                self.handles.pop(handle,None)
            async def generate(self,ids,maximum,stops,**kw):
                candidates=[self.current,*self.handles.values()]
                cached=max((len(t) for t in candidates if ids[:len(t)]==t),default=0)
                await kw['progress'].put({'cache':cached})
                await asyncio.sleep(0)
                new=[999] if maximum else []
                self.current=[*ids,*new];self.handles[kw['keep']]=self.current
                for token in new:yield token,None,None
                yield None,{'reason':'eos' if maximum else 'length','kept':len(self.current),
                            'decode_ms':1,'prefill_ms':1},None
        routes={}
        class App:
            def post(self,path):
                def register(fn):routes[path]=fn;return fn
                return register
        class Request:
            def __init__(self,body):self.body=body
            async def json(self):return self.body
        engine=Engine()
        api=SimpleNamespace(**{key:lambda *a,**kw:None for key in
            ('shield_messages','shield_kwargs','tokenize_offsets','textify_pad_mentions','token_bytes')})
        tokenizer=SimpleNamespace(eos_token_id=1,convert_tokens_to_ids=lambda _:2)
        with patch.object(halogen_control,'sys',SimpleNamespace(modules={'__main__':api})),patch.dict('sys.modules',{'fastapi':SimpleNamespace(Request=Request)}):
            halogen_control.install(App(),tokenizer,engine)
        async def call(op,**body):
            reply=await routes['/control'](Request({'op':op,**body}))
            self.assertNotIn('error',reply)
            return reply['result']
        await call('select',lane=0,owner='generated')
        original=list(range(100))
        await call('prefill',lane=0,tokens=original[:68],held=0,max_input_tokens=1024,keep_prefix=True)
        await call('prefill',lane=0,tokens=original,held=68,max_input_tokens=1024,keep_prefix=False)
        await call('think',lane=0,tokens=original,held=100,max_new=1,max_input_tokens=1024)
        old_handles=set(engine.handles)
        self.assertEqual(len(old_handles),2)
        # Compaction or context trim diverges from both retained prefixes.
        compacted=list(range(500,560))
        selected=await call('select',lane=0,owner='generated',tokens=compacted)
        self.assertEqual(selected['tokens'],[])
        self.assertEqual(engine.handles,{})
        self.assertTrue(old_handles.issubset(set(engine.released)))
        # First cold-prefill chunk must not coexist with the stale prompt_handle.
        await call('prefill',lane=0,tokens=compacted[:20],held=0,max_input_tokens=20,keep_prefix=False)
        self.assertEqual(len(engine.handles),1)
        self.assertEqual(list(engine.handles.values()),[compacted[:20]])
