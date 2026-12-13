"""Request forwarding exposes measured progress without retaining output in telemetry."""
import asyncio
import json
from unittest.mock import patch

from aiohttp import web

from cointos_scheduler import inference_control, metrics
from tests.scheduler.test_inference_recovery import InferenceHTTPFixture, _sse_chunk
from tests.scheduler.test_runtime import start


class RequestTelemetry(InferenceHTTPFixture):
    async def test_pooled_request_progress_and_cleanup(self):
        await self.check_stream(False)

    async def test_upstream_scheduler_progress_and_cleanup(self):
        await self.check_stream(True)

    async def test_timing_counters_push_live_throughput_without_tool_logprobs(self):
        await self.check_stream(False, timing_counts=True)

    async def test_failure_removes_request_observations(self):
        async def upstream(request):
            return web.json_response({'error':{'message':'invalid request'}},status=400)
        provider=web.Application()
        provider.router.add_post('/v1/chat/completions',upstream)
        runner,provider_url=await start(provider)
        self.addAsyncCleanup(runner.cleanup)
        app,_,url=await self.start_runtime(provider_url,location='local',
            extra_config={'inference_retry_attempts':1})
        self._create_instance(app)
        async with self.http.post(url+'/v1/chat/completions',
                json={'stream':True,'messages':[{'role':'user','content':'x'}]},
                headers=self._auth(app)) as response:
            self.assertEqual(response.status,502)
            await response.read()
        await asyncio.gather(*tuple(app['service']['inference_tasks']))
        self.assertEqual(app['service']['request_metrics'],{})
        self.assertEqual(inference_control.snapshot(app['service'])['throughput']['total_tps'],0)

    async def check_stream(self, direct, timing_counts=False):
        release = asyncio.Event()
        sent = asyncio.Event()
        async def upstream(request):
            response = web.StreamResponse(headers={'Content-Type':'text/event-stream'})
            await response.prepare(request)
            await response.write(b'data: {"prompt_progress":{"total":40,"cache":10,"processed":30},"choices":[]}\n\n')
            if timing_counts:
                await response.write(b'data: {"id":"counter-stream","object":"chat.completion.chunk","choices":[{"delta":{"reasoning_content":"PRIVATE_CANARY"},"finish_reason":null}],"timings":{"predicted_n":2,"predicted_ms":50}}\n\n')
            else:
                await response.write(b'data: {"choices":[{"delta":{"reasoning_content":"PRIVATE_CANARY"},"logprobs":{"content":[{"token":"PRIVATE_CANARY"},{"token":"x"}]}}]}\n\n')
            sent.set()
            await release.wait()
            await response.write(_sse_chunk(finish='stop')+b'data: [DONE]\n\n')
            return response
        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        runner, provider_url = await start(provider)
        self.addAsyncCleanup(runner.cleanup)
        app, _, url = await self.start_runtime(provider_url,location='local')
        svc=app['service']
        svc['config']['backends']['fixture']['upstream_scheduler']=direct
        self._create_instance(app)
        response = await self.http.post(url+'/v1/chat/completions',
            json={'stream':True,'messages':[{'role':'user','content':'PRIVATE_CANARY'}]},
            headers=self._auth(app))
        try:
            await asyncio.wait_for(sent.wait(),1)
            # Reading through the second event confirms the scheduler consumed both.
            marker=b'timings' if timing_counts else b'logprobs'
            while marker not in await asyncio.wait_for(response.content.readline(),1):
                pass
            snap=inference_control.snapshot(svc)
            self.assertTrue(snap['scheduler']['available'])
            self.assertFalse(snap['scheduler']['can_control'])
            self.assertEqual(snap['memory']['models'][0]['id'],'fixture')
            entry=snap['instances']['agent1']
            self.assertEqual((entry['running'],entry['queued'],entry['decoding']),(1,0,1))
            self.assertEqual(entry['prompt_tokens'],40)
            self.assertEqual(entry['generated_tokens'],2)
            self.assertIsInstance(entry['queued_at'],float)
            self.assertLessEqual(entry['queued_at'],entry['updated_at'])
            self.assertGreater(snap['throughput']['instances']['agent1'],0)
            if timing_counts:
                self.assertEqual(entry['active_decode_tps'],40)
            self.assertEqual(len(snap['requests']),1)
            self.assertNotIn('PRIVATE_CANARY',json.dumps(snap))
        finally:
            release.set()
            await response.read()
            response.close()
        self.assertEqual(svc['request_metrics'],{})
        self.assertFalse(inference_control.snapshot(svc)['instances'].get('agent1',{}).get('active',False))


def test_numeric_progress_handles_fragmented_sse_and_usage_without_double_counting():
    metric=metrics.new()
    payload=b'data: {"prompt_progress":{"total":100,"cache":40,"processed":60},"choices":[]}\n\n'
    metrics.observe(metric,payload[:20],1)
    metrics.observe(metric,payload[20:],1)
    assert metric['live']['phase']=='prefill'
    assert metric['live']['prompt_tokens']==100
    assert metric['live']['generated_tokens'] is None
    metrics.observe(metric,b'data: {"choices":[{"delta":{"content":"hello"},"logprobs":{"content":[{},{}]}}]}\n\n',2)
    metrics.observe(metric,b'data: {"usage":{"prompt_tokens":100,"completion_tokens":3}}\n\n',3)
    assert metric['live']['phase']=='decode'
    assert metric['live']['stream_tokens']==2
    assert metric['live']['generated_tokens']==3


def test_per_token_timings_are_cumulative_deduplicated_and_not_terminal_usage_spikes():
    metric=metrics.new()
    def frame(count, *, finish=None, stream='a', logprobs=False):
        choice={'delta':{'content':'PRIVATE_CANARY'},'finish_reason':finish}
        if logprobs:choice['logprobs']={'content':[{}]}
        data={'id':stream,'choices':[choice],'timings':{'predicted_n':count}}
        metrics.observe(metric,b'data: '+json.dumps(data).encode()+b'\n\n',1)
    frame(2)
    assert metric['live']['stream_tokens']==2
    frame(2)
    assert metric['live']['stream_tokens']==2
    frame(3,logprobs=True)
    assert metric['live']['stream_tokens']==3
    frame(100,finish='stop')
    assert metric['live']['stream_tokens']==3
    frame(1,stream='b')
    assert metric['live']['stream_tokens']==4
    other=metrics.new()
    metrics.observe(other,b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"timings":{"predicted_n":100}}\n\n',1)
    assert other['live']['stream_tokens']==0


def test_request_execution_without_token_counts_counts_streamed_chunks_and_invents_no_prefill():
    metric=metrics.new(instance='a')
    metric['live']['phase']='active'
    svc={'config':{'backends':{},'slice_seconds':5},'request_metrics':{'r':metric}}
    entry=inference_control.snapshot(svc)['instances']['a']
    assert entry['reading']==0
    assert entry['executing']==1
    assert entry['prompt_tokens'] is None
    assert entry['generated_tokens'] is None
    # A plain OpenAI delta chunk is one observed output event, so it is counted
    # (6b83b29a); a prefill count the stream never reported stays absent.
    metrics.observe(metric,b'data: {"choices":[{"delta":{"content":"many words in one chunk"}}]}\n\n',1)
    entry=inference_control.snapshot(svc)['instances']['a']
    assert entry['decoding']==1
    assert entry['generated_tokens']==1
    assert entry['prompt_tokens'] is None
    assert metric['live']['stream_tokens']==1


def test_request_queue_age_survives_polls_and_new_arrivals_without_inventing_progress():
    with patch('cointos_scheduler.metrics.time.time',return_value=100.0):
        oldest=metrics.new(instance='a')
    with patch('cointos_scheduler.metrics.time.time',return_value=200.0):
        newest=metrics.new(instance='a')
    svc={'config':{'backends':{},'slice_seconds':5},
         'request_metrics':{'old':oldest,'new':newest}}
    for _ in range(2):
        snap=inference_control.snapshot(svc)
        entry=snap['instances']['a']
        assert entry['queued_at']==100.0
        assert (entry['queued'],entry['running'])==(2,0)
        assert entry['updated_at'] is None
        assert entry['generated_tokens'] is None
        assert [r['queued_at'] for r in snap['requests']]==[100.0,200.0]
    oldest['live']['phase']='active'
    entry=inference_control.snapshot(svc)['instances']['a']
    assert entry['queued_at']==100.0
    assert entry['updated_at'] is None
    assert (entry['queued'],entry['running'])==(1,1)
    del svc['request_metrics']['old']
    assert inference_control.snapshot(svc)['instances']['a']['queued_at']==200.0


def test_step_queue_age_and_legacy_missing_timestamps_remain_truthful():
    svc={'config':{'backends':{},'slice_seconds':5},'pools':{'local':{
        'old':{'owner':'a','queued_at':100.0},
        'legacy':{'owner':'b'},
        'invalid':{'owner':'c','queued_at':float('nan')},
    }}}
    snap=inference_control.snapshot(svc)
    assert snap['instances']['a']['queued_at']==100.0
    assert snap['instances']['a']['updated_at'] is None
    assert snap['instances']['a']['queued']==1
    assert snap['instances']['b']['queued_at'] is None
    assert snap['instances']['c']['queued_at'] is None
