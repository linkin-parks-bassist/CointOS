"""The actual frontend keeps a safe prefix while the prompt's final tokens change."""
import asyncio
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
        await call('select',lane=0,owner='generated')
        original=list(range(100))
        await call('prefill',lane=0,tokens=original[:68],held=0,max_input_tokens=1024,keep_prefix=True)
        await call('prefill',lane=0,tokens=original,held=68,max_input_tokens=1024,keep_prefix=False)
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
