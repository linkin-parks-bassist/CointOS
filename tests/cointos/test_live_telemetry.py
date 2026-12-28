"""Focused tests for per-execution live numeric telemetry, aggregation, and canary exclusion."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cointos_scheduler import inference_control
from cointos import dashboard, storage as dbs, telemetry


class LiveTelemetryTests(unittest.TestCase):
    def test_runtime_progress_and_snapshot_aggregate_multi_job_owner_and_exclude_canaries(self):
        svc = {
            'config': {
                'slice_seconds': 5,
                'backends': {
                    'local': {'mode': 'step', 'location': 'local', 'model': 'gen-m', 'weights_bytes': 1024},
                },
            },
            'pools': {
                'local': {
                    'job-1': {
                        'owner': 'inst-alpha',
                        'native': {
                            'prompt': [10, 20, 30, 40],
                            'generated': [1, 2, 3, 4, 5, 6],
                            'prefill_tokens': 4,
                            'decode_seconds': 0.5,
                            'text': 'CANARY_NATIVE_TEXT',
                        },
                        'native_metrics': {},
                        'body': {'messages': [{'role': 'user', 'content': 'CANARY_PROMPT_BODY'}], 'tools': ['CANARY_TOOL']},
                    },
                    'job-2': {
                        'owner': 'inst-alpha',
                        'native': {
                            'prompt': [11, 22],
                            'generated': [7, 8],
                            'prefill_tokens': 2,
                            'decode_seconds': 0.5,
                        },
                        'native_metrics': {'cache_tokens': 120, 'kept_tokens': 100},
                        'body': {'api_key': 'CANARY_CREDENTIAL'},
                    },
                    'job-3': {
                        'owner': 'inst-alpha',
                        'native': None,
                        'native_metrics': {},
                        'body': {'prompt': 'CANARY_QUEUED_BODY'},
                    },
                }
            },
        }
        inference_control.progress(svc, svc['pools']['local']['job-1'], {
            'native_metrics': {
                'tokens': list(range(20)),
                'generation_seconds': 0.25,
                'cache_tokens': 300,
                'kept_tokens': 250,
                'prefill_tokens': 4,
                'prompt': 'CANARY_METRIC_PROMPT',
            }
        })
        snap = inference_control.snapshot(svc)
        dumped = json.dumps(snap)
        self.assertNotIn('CANARY', dumped)
        self.assertNotIn('tokens', snap['instances']['inst-alpha'])

        inst = snap['instances']['inst-alpha']
        self.assertTrue(inst['active'])
        self.assertEqual(inst['queued'], 1)
        self.assertEqual(inst['running'], 2)
        self.assertEqual(inst['prompt_tokens'], 6)
        self.assertEqual(inst['generated_tokens'], 8)
        self.assertEqual(inst['cache_tokens'], 420)
        self.assertEqual(inst['kept_tokens'], 350)
        self.assertAlmostEqual(inst['active_decode_tps'], 8.0)
        self.assertAlmostEqual(inst['native_chunk_tps'], 80.0)
        self.assertAlmostEqual(inst['live_ewma_tps'], 80.0)

        # After pool clears, active counts become None (unavailable), while last-completed chunk speed remains cached.
        svc['pools']['local'].clear()
        idle_snap = inference_control.snapshot(svc)
        idle_inst = idle_snap['instances']['inst-alpha']
        self.assertFalse(idle_inst['active'])
        self.assertEqual(idle_inst['queued'], 0)
        self.assertEqual(idle_inst['running'], 0)
        self.assertIsNone(idle_inst['prompt_tokens'])
        self.assertIsNone(idle_inst['generated_tokens'])
        self.assertIsNone(idle_inst['active_decode_tps'])
        self.assertAlmostEqual(idle_inst['native_chunk_tps'], 80.0)
        self.assertEqual(idle_inst['last_cache_tokens'], 300)

    def test_telemetry_instances_whitelists_and_rejects_nonfinite_and_canaries(self):
        projected = telemetry.instances({
            'inst-a': {
                'active': True,
                'prompt_tokens': 512,
                'generated_tokens': 64,
                'active_decode_tps': 42.5,
                'cache_tokens': 400,
                'native_chunk_tps': float('nan'),
                'live_ewma_tps': -5.0,
                'prompt': 'CANARY_LEAK',
                'token_ids': [1, 2, 3],
                'credentials': 'CANARY_SECRET',
            },
            '': {'active': True},
            'bad': 'CANARY_BAD',
        })
        self.assertNotIn('CANARY', json.dumps(projected))
        self.assertEqual(list(projected.keys()), ['inst-a'])
        self.assertTrue(projected['inst-a']['active'])
        self.assertEqual(projected['inst-a']['prompt_tokens'], 512)
        self.assertEqual(projected['inst-a']['active_decode_tps'], 42.5)
        self.assertIsNone(projected['inst-a']['native_chunk_tps'])
        self.assertIsNone(projected['inst-a']['live_ewma_tps'])
        self.assertNotIn('token_ids', projected['inst-a'])

    def test_dashboard_snapshot_merges_live_telemetry_and_persisted_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp) / 'events')
            with dbs.transaction(root) as db:
                dbs.put(db, 'identities', 'alpha', {
                    'id': 'alpha', 'instance': 'inst-alpha', 'station': 'st-1',
                    'backend': 'local', 'state': 'active', 'definition': {'name': 'Alpha'},
                })
                dbs.put(db, 'identities', 'beta', {
                    'id': 'beta', 'instance': 'inst-beta', 'station': 'st-1',
                    'backend': 'local', 'state': 'idle', 'definition': {'name': 'Beta'},
                })
                dbs.put(db, 'ephemera', 'job-9', {
                    'id': 'job-9', 'parent': 'alpha', 'station': 'st-1',
                    'backend': 'local', 'state': 'running', 'created_at': 1700000000.0,
                })
            svc = {'root': root, 'config': {'scheduler_url': 'http://runtime.invalid'}, 'runtime_token': 'CANARY_TOKEN'}

            async def fake_runtime(_service, action):
                if action == 'backends':
                    return {'local': {'location': 'local'}}
                if action == 'metrics':
                    return {
                        'totals': {
                            'requests': 3, 'completed': 3, 'failed': 0, 'uncertain': 0, 'queued': 0,
                            'wall_seconds_avg': 1.5, 'first_output_seconds_avg': 0.2,
                            'cache_reuse_ratio': 0.75, 'generation_tps_avg': 55.2,
                            'tokens': {'total': {'prompt_tokens': 1000, 'completion_tokens': 200, 'total_tokens': 1200, 'cached_tokens': 750},
                                       'latest': {'prompt_tokens': 400, 'completion_tokens': 80, 'total_tokens': 480, 'cached_tokens': 300}},
                        },
                        'instances': {
                            'inst-beta': {
                                'instance': 'inst-beta', 'backend': 'local', 'location': 'local',
                                'requests': 2, 'completed': 2, 'failed': 0, 'uncertain': 0, 'queued': 0,
                                'cache_reuse_ratio': 0.8, 'generation_tps_avg': 61.5,
                                'prefill_tps_ewma': 700.0, 'generation_tps_ewma': 53.0,
                                'tokens': {'total': {'prompt_tokens': 800, 'completion_tokens': 150, 'total_tokens': 950, 'cached_tokens': 640},
                                           'latest': {'prompt_tokens': 400, 'completion_tokens': 80, 'total_tokens': 480, 'cached_tokens': 320}},
                                'secret_transcript': 'CANARY_METRICS_LEAK',
                            },
                        },
                    }
                if action.endswith('/status'):
                    return {'phase': 'active', 'requests': [{'state': 'running'}, {'state': 'complete'}]}
                return None

            raw_telemetry = {
                'generation': {'available': True, 'native_chunk_tps': 70.0, 'live_ewma_tps': 68.0, 'queued': 0, 'running': 1, 'prompt_tokens': 500, 'generated_tokens': 40},
                'scheduler': {'available': True, 'can_control': False, 'chunk_tokens': 64, 'read_chunk_tokens': 512, 'slice_seconds': 5},
                'memory': {'available': True, 'headroom_bytes': 1024},
                'instances': {
                    'inst-alpha': {
                        'active': True, 'queued': 0, 'running': 1, 'reading': 0,
                        'prompt_tokens': 500, 'generated_tokens': 40, 'cache_tokens': 350,
                        'active_decode_tps': 72.4, 'native_chunk_tps': 70.0,
                        'prompt_text': 'CANARY_LIVE_PROMPT',
                    },
                },
            }
            with patch.object(telemetry, 'runtime_call', return_value=raw_telemetry), patch.object(telemetry, 'host', return_value={}):
                view = asyncio.run(dashboard.snapshot(svc, fake_runtime))

            serialized = json.dumps(view)
            self.assertNotIn('CANARY', serialized)
            alpha_t = view['telemetry']['instances']['inst-alpha']
            self.assertTrue(alpha_t['active'])
            self.assertEqual(alpha_t['running'], 1)
            self.assertEqual(alpha_t['completed'], 1)
            self.assertAlmostEqual(alpha_t['active_decode_tps'], 72.4)
            self.assertEqual(alpha_t['cache_tokens'], 350)

            beta_t = view['telemetry']['instances']['inst-beta']
            self.assertNotIn('active', beta_t)
            beta_m = view['metrics']['instances']['inst-beta']
            self.assertAlmostEqual(beta_m['generation_tps_avg'], 61.5)
            self.assertEqual(beta_m['tokens']['latest']['cached_tokens'], 320)
            self.assertAlmostEqual(view['metrics']['totals']['generation_tps_avg'], 55.2)

            html = dashboard.page()
            self.assertEqual(beta_m['prefill_tps_ewma'], 700.0)
            self.assertEqual(beta_m['generation_tps_ewma'], 53.0)
            self.assertIn("{ label: 'Decoding'", html)
            self.assertIn("new EventSource('/dashboard/stream')", html)
            self.assertNotIn('active_decode_tps', html)
            self.assertNotIn('Typical speed', html)
            self.assertNotIn('Typical decode', html)
            self.assertIn('Idle · last local activity', html)
            self.assertNotIn('active · unavailable', html)


def test_dashboard_curves_hold_between_samples_and_settle_while_hidden():
    import subprocess
    html = dashboard.page()
    source = html[html.index('  const SMOOTH ='):html.index('  function fmtPfProgress')]
    source += html[html.index('  function ingestChannel'):html.index('  function ingest(d)')]
    script = '''const WINDOW_SECONDS=120, isNum=Number.isFinite;
    const assert=require('node:assert/strict');
    ''' + source + '''
    for (const ch of [live.decode,live.prefill]) {
        // As in ingest(), advance time before applying the event's rates.
        advanceChannel(ch,1);
        ingestChannel(ch,{a:{at:1,tps:80}},80,true,80);
        advanceChannel(ch,9);
        assert(Math.abs(ch.ema - 80*(1-Math.exp(-8/SMOOTH))) < 1e-8);
        assert(ch.ema > 79 && ch.ema <= 80);
        advanceChannel(ch,11);
        ingestChannel(ch,{a:{at:1,tps:0}},0,true,0);
        advanceChannel(ch,15);
        assert(ch.ema > 79);
        ingestChannel(ch,{},0,false,0);
        advanceChannel(ch,16);
        assert(ch.ema > 0 && ch.ema < 79);
        const line={setAttribute(k,v){this.path=v}};
        drawChannelSpark(ch,line,{setAttribute(){}},16.01);
        const saved=JSON.stringify(ch.history);
        const tip=ch.history.at(-1);
        const oldPath=line.path;
        drawChannelSpark(ch,line,{setAttribute(){}},16.025);
        assert.equal(JSON.stringify(ch.history.slice(0,-1)),saved);
        assert.equal(ch.history.at(-2),tip);
        assert.equal(line.path.split(' L').length,oldPath.split(' L').length+1);
        drawChannelSpark(ch,line,{setAttribute(){}},60);
        assert(ch.ema < 1e-12);
        assert(ch.history.find(([t])=>t>=30)[1] < 0.001);
        const idleStart = ch.history.find(([t])=>t===15)[1];
        const decay = ch.history.filter(([t])=>t>=15 && t<=43);
        assert(decay.length >= 28*29);
        for (const [t,v] of decay)
            assert(Math.abs(v-idleStart*Math.exp(-(t-15)/SMOOTH)) < 1e-9);
        assert(decay.find(([t])=>t>=21)[1] < 0.55);
        assert.equal(line.path.match(/M/g).length,1);
        assert(line.path.includes(' L') && !/NaN|Infinity| [QTHV]/.test(line.path));
    }'''
    subprocess.run(['node','-e',script],check=True)
