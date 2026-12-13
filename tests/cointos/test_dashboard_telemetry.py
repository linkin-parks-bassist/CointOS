"""Numeric telemetry and official scheduler controls use generated files and fake gateways."""
import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
import pytest
from aiohttp.test_utils import TestClient, TestServer
from aiohttp import ClientSession, web
from cointos import telemetry, service, storage


class HostTelemetry(unittest.TestCase):
    def test_whitelisted_host_files_and_gateway_values_do_not_leak_content(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);proc=root/'proc';proc.mkdir();(proc/'meminfo').write_text('MemTotal: 1000 kB\nMemAvailable: 400 kB\nSwapTotal: 200 kB\nSwapFree: 50 kB\nPrivateField: 999 kB\n')
            device=root/'sys/class/drm/card0/device';sensors=device/'hwmon/hwmon0';sensors.mkdir(parents=True)
            for name,value in [('gpu_busy_percent','72'),('mem_info_vram_total','10000'),('mem_info_vram_used','4000')]: (device/name).write_text(value)
            for name,value in [('temp1_input','65000'),('power1_average','90000000'),('freq1_input','2500000000')]: (sensors/name).write_text(value)
            view=telemetry.host(proc,root/'sys')
            self.assertEqual(view['ram_used_bytes'],600*1024);self.assertEqual(view['swap_used_bytes'],150*1024)
            self.assertEqual(view['gpu_busy_percent'],72);self.assertEqual(view['gpu_temp_c'],65)
            self.assertEqual(view['gpu_power_w'],90);self.assertEqual(view['gpu_clock_mhz'],2500)
            self.assertNotIn('PrivateField',view)

    def test_runtime_projection_omits_unrelated_fields(self):
        raw={'available':True,'native_chunk_tps':94.5,'live_ewma_tps':88,'secret':'PRIVATE_PROMPT'}
        self.assertEqual(telemetry.generation(raw)['native_chunk_tps'],94.5)
        self.assertNotIn('PRIVATE',json.dumps(telemetry.generation(raw)))
        self.assertFalse(telemetry.scheduler_view(None)['available'])
        self.assertIsNone(telemetry.generation(None)['native_chunk_tps'])

    def test_local_generation_is_wall_clock_throughput_not_a_sum_of_slice_speeds(self):
        rates=telemetry.throughput({'tau_seconds':2.0,'total_tps':55.0,'instances':{'a':40.0,'b':15.0,'c':0.01,'':9.0,'d':'x'},'secret':'PRIVATE'})
        self.assertEqual(rates,{'tau_seconds':2.0,'total_tps':55.0,'instances':{'a':40.0,'b':15.0,'c':0.01}})
        self.assertEqual(telemetry.local_generation(rates),{'tps':55.0,'agents':2})
        self.assertIsNone(telemetry.throughput(None))
        self.assertEqual(telemetry.local_generation(None),{'tps':None,'agents':0})


class SchedulerControls(unittest.IsolatedAsyncioTestCase):
    async def test_admin_authorization_preserves_request_mode_control_capability(self):
        state={'token':'generated-admin','config':{},'dashboard_sessions':{}}
        settings={'available':True,'can_control':False}
        app=web.Application();app['service']=state;app.router.add_route('*','/{tail:.*}',service.handle)
        with patch('cointos.dashboard.snapshot',new=AsyncMock(return_value={'telemetry':{'scheduler':settings}})), \
                patch.object(telemetry,'snapshot',new=AsyncMock(return_value={'scheduler':settings})):
            async with TestClient(TestServer(app)) as http:
                for path in ('/dashboard/data','/dashboard/scheduler'):
                    response=await http.get(path,headers={'Authorization':'Bearer generated-admin'})
                    self.assertEqual(response.status,200)
                    value=await response.json()
                    scheduler=value['telemetry']['scheduler'] if path.endswith('/data') else value
                    self.assertTrue(scheduler['available'])
                    self.assertFalse(scheduler['can_control'])

    async def test_authenticated_dashboard_controls_use_the_runtime_only(self):
        with tempfile.TemporaryDirectory() as temp:
            state={'root':storage.initialize(Path(temp)/'events'),'token':'generated-admin','config':{'scheduler_url':'http://runtime.invalid'},'runtime_token':'generated','dashboard_sessions':{}}
            calls=[];settings={'chunk_tokens':128,'read_chunk_tokens':1024,'slice_seconds':5,'available':True,'can_control':True}
            def runtime(svc,action,body=None):
                calls.append((action,body))
                if action=='telemetry':return {'scheduler':dict(settings),'generation':{},'memory':{}}
                self.assertEqual(action,'scheduler');settings.update(body);return {**settings,'secret':'NEVER_EXPOSE'}
            app=web.Application();app['service']=state;app.router.add_route('*','/{tail:.*}',service.handle)
            runner=web.AppRunner(app);await runner.setup();site=web.TCPSite(runner,'127.0.0.1',0);await site.start();url='http://127.0.0.1:'+str(site._server.sockets[0].getsockname()[1])
            try:
                with patch.object(telemetry,'runtime_call',side_effect=runtime),patch.object(telemetry,'host',return_value={}):
                    async with ClientSession() as http:
                        async with http.post(url+'/dashboard/scheduler',json={'chunk_tokens':512,'slice_seconds':2,'read_chunk_tokens':2048},headers={'Authorization':'Bearer generated-admin'}) as response:
                            self.assertEqual(response.status,200);value=await response.json()
                            self.assertEqual(value['chunk_tokens'],512);self.assertEqual(value['read_chunk_tokens'],2048)
                            self.assertNotIn('secret',value)
                        state['dashboard_sessions']['generated-session']=time.time()+60
                        async with http.post(url+'/dashboard/scheduler',json={'chunk_tokens':128,'slice_seconds':5},headers={'Cookie':'agent_dashboard=generated-session','Origin':url}) as response:self.assertEqual(response.status,200)
                        async with http.post(url+'/dashboard/scheduler',json={'chunk_tokens':1},headers={'Cookie':'agent_dashboard=generated-session','Origin':'http://unrelated.invalid'}) as response:self.assertEqual(response.status,403)
                        for body in ({'chunk_tokens':True},{'slice_seconds':-1},{'unknown':1}):
                            async with http.post(url+'/dashboard/scheduler',json=body,headers={'Authorization':'Bearer generated-admin'}) as response:self.assertEqual(response.status,400)
                        async with http.post(url+'/dashboard/scheduler',json={'chunk_tokens':1}) as response:self.assertEqual(response.status,401)
                self.assertEqual(sum(action=='scheduler' for action,_ in calls),2)
            finally:await runner.cleanup()

    async def test_unavailable_runtime_has_no_gateway_fallback_and_cache_is_shared(self):
        state={'config':{'scheduler_url':'http://runtime.invalid'},'runtime_token':'generated'}
        with patch.object(telemetry,'runtime_call',side_effect=RuntimeError('SECRET_PRIVATE_ERROR')) as call,patch.object(telemetry,'host',return_value={}):
            one,two=await asyncio.gather(telemetry.snapshot(state),telemetry.snapshot(state))
            self.assertEqual(call.call_count,1);self.assertFalse(one['scheduler']['available'])
            self.assertIsNone(one['generation']['native_chunk_tps']);self.assertNotIn('SECRET',json.dumps(two))
            self.assertEqual(call.call_args.args[1],'telemetry')

    def test_prefill_speed_and_progress_percentage_projected_to_dashboard(self):
        from cointos_scheduler import inference_control
        from cointos import dashboard
        svc = {
            'config': {'slice_seconds': 2.0, 'max_concurrent_local': 1, 'backends': {'local': {'mode': 'step', 'location': 'local', 'model': 'Qwen4'}}},
            'pools': {'local': {'job1': {
                'id': 'job1', 'owner': 'amateur', 'paused': False,
                'native': {'prompt': [1] * 48000, 'generated': [], 'prefill_tokens': 12000, 'prefill_seconds': 20.0, 'prefill_position': 12000},
            }}},
            'request_metrics': {},
        }
        inference_control.progress(svc, svc['pools']['local']['job1'], {
            'native_metrics': {'position': 12000, 'prefill_tokens': 512, 'prefill_seconds': 0.8, 'cache_tokens': 11488},
        })
        snap = inference_control.snapshot(svc)
        inst = snap['instances']['amateur']
        self.assertEqual(inst['prefill_position'], 12000)
        self.assertAlmostEqual(inst['prefill_pct'], 25.0, places=2)
        self.assertAlmostEqual(inst['prefill_tps'], 640.0, places=2)
        projected = telemetry.instances({'amateur': inst})['amateur']
        self.assertEqual(projected['prefill_position'], 12000)
        self.assertAlmostEqual(projected['prefill_pct'], 25.0, places=2)
        self.assertAlmostEqual(projected['prefill_tps'], 640.0, places=2)
        self.assertIn('id="tps-unit"', dashboard._HTML)
        self.assertIn('tok/s prefill', dashboard._HTML)
        self.assertIn('id="spark-pf-line"', dashboard._HTML)
        self.assertIn('function advanceChannel', dashboard._HTML)
        self.assertNotIn('pts.push([now', dashboard._HTML)
        self.assertNotIn('Math.exp(-Math.max(0, now - lane.at)', dashboard._HTML)
        self.assertNotIn('Configured model', dashboard._HTML)
        self.assertIn('ram_resident_bytes', dashboard._HTML)
        self.assertNotIn("h: 'Last request'", dashboard._HTML)
        self.assertIn('function prefillSummary', dashboard._HTML)

    async def test_localhost_metrics_endpoint_exposes_decode_and_prefill_without_auth(self):
        from unittest import mock
        from cointos import storage as dbs
        from cointos_scheduler.throughput import Meter
        meter = Meter(tau_seconds=3.0, clock=lambda: 100.0)
        meter.record('inst-a', 90, at=100.0)
        meter.record_prefill('inst-b', 600, position=1024, total=4096, at=100.0)
        rates = meter.rates(now=100.0)
        self.assertAlmostEqual(rates['decode_tps'], 30.0, places=2)
        self.assertAlmostEqual(rates['prefill_tps'], 200.0, places=2)
        self.assertEqual(rates['prefill']['inst-b']['position'], 1024)
        self.assertEqual(rates['prefill']['inst-b']['total'], 4096)

        with tempfile.TemporaryDirectory() as tmp:
            state = {'root': dbs.initialize(Path(tmp)), 'token': 'admin-token', 'runtime_token': 'rt-tok',
                     'config': {'scheduler_url': 'http://127.0.0.1:4212'}, 'closing': False}
            app = web.Application(); app['service'] = state; app.router.add_route('*', '/{tail:.*}', service.handle)
            async def fake_runtime(_service, action, _body=None):
                if action == 'telemetry':
                    return {'sampled_at': 100.0, 'throughput': rates, 'generation': {'running': 1}, 'memory': {'headroom_bytes': 1024}}
                return {}
            with mock.patch.object(service, 'runtime', side_effect=fake_runtime):
                async with TestClient(TestServer(app)) as client:
                    for path in ('/metrics', '/dashboard/metrics'):
                        resp = await client.get(path)
                        self.assertEqual(resp.status, 200)
                        data = await resp.json()
                        self.assertAlmostEqual(data['decode_tps'], 30.0, places=2)
                        self.assertAlmostEqual(data['prefill_tps'], 200.0, places=2)
                        self.assertEqual(data['prefill_instances']['inst-b']['position'], 1024)
                        self.assertIn('host', data)

    def test_host_memory_reports_resident_bytes_including_file_cache_and_single_active_model(self):
        from cointos_scheduler import inference_control
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp) / 'proc'
            sys_dir = Path(tmp) / 'sys'
            proc.mkdir(); sys_dir.mkdir()
            (proc / 'meminfo').write_text(
                'MemTotal:       134217728 kB\n'
                'MemFree:         12582912 kB\n'
                'MemAvailable:    90177536 kB\n'
                'Buffers:          1048576 kB\n'
                'Cached:          73400320 kB\n'
                'SwapTotal:       16777216 kB\n'
                'SwapFree:        16777216 kB\n'
            )
            h = telemetry.host(proc=proc, sys=sys_dir)
            # Resident RAM = MemTotal - MemFree = 116 GiB (includes 71 GiB mmap'd model file cache)
            self.assertEqual(h['ram_resident_bytes'], (134217728 - 12582912) * 1024)
            self.assertEqual(h['ram_cached_bytes'], (73400320 + 1048576) * 1024)
            self.assertEqual(h['ram_free_bytes'], 12582912 * 1024)
            self.assertIn('MemTotal - MemFree', h['ram_accounting'])

        # Unused secondary local alias (gufo_custom) must not appear as a disagreeing Configured model
        svc = {
            'config': {
                'default_backend': 'local',
                'slice_seconds': 5, 'chunk_tokens': 128, 'read_chunk_tokens': 1024,
                'backends': {
                    'local': {'location': 'local', 'mode': 'step', 'model': 'Qwen3.8-Flash-Next-Halogen', 'weights_bytes': 66687678432},
                    'gufo_custom': {'location': 'local', 'mode': 'request', 'model': 'Qwen3.8-Flash-Next-Gufo-Custom'},
                },
            },
            'pools': {},
            'request_metrics': {},
        }
        snap = inference_control.snapshot(svc)
        self.assertEqual([m['id'] for m in snap['memory']['models']], ['Qwen3.8-Flash-Next-Halogen'])

    @pytest.mark.slow
    def test_sparse_samples_never_dip_chart_tip_toward_zero_between_updates(self):
        import re
        import shutil
        import subprocess
        from cointos import dashboard
        node = shutil.which('node')
        if not node:
            self.skipTest('node not available')
        html = dashboard._HTML
        # Extract the live chart JS functions directly from dashboard._HTML so the real code is tested.
        m = re.search(
            r"(function makeChannel\(minScale\)[\s\S]*?function ingest\(d\) \{[\s\S]*?\n  \})",
            html,
        )
        self.assertIsNotNone(m, 'could not locate chart functions in dashboard._HTML')
        snippet = m.group(1)
        harness = f"""
const WINDOW_SECONDS = 120;
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const fmtCompact = (v) => String(v);
const fmtRate = (v) => v.toFixed(1) + ' tok/s';
const $ = () => ({{ textContent: '', className: '' }});
const el = () => ({{}});
const document = {{ hidden: false, createTextNode: () => ({{}}) }};
{snippet}

function makeSvgEl() {{
  return {{ d: '', setAttribute(k, v) {{ if (k === 'd') this.d = v; }} }};
}}
const lineEl = makeSvgEl();
const areaEl = makeSvgEl();

// Feed 3 sparse real samples at 80.0 tok/s separated by multi-second gaps.
ingest({{ now: 1000.0, decode_tps: 80.0, prefill_tps: 0, instances: {{ a: {{ tps: 80.0, at: 1000.0 }} }} }});
ingest({{ now: 1001.0, decode_tps: 80.0, prefill_tps: 0, instances: {{ a: {{ tps: 80.0, at: 1001.0 }} }} }});

const tipYs = [];
// Draw repeatedly between updates (1001.2 .. 1003.4) with NO new samples arriving.
for (const t of [1001.0, 1001.2, 1001.5, 1002.0, 1002.8, 1003.4]) {{
  drawChannelSpark(live.decode, lineEl, areaEl, t);
  const segs = lineEl.d.slice(1).split(' L');
  const lastY = Number(segs[segs.length - 1].split(',')[1]);
  tipYs.push({{ t, count: live.decode.history.length, lastY, ema: live.decode.ema }});
}}
// Arrive next real sample at 1003.5 still at 80.0 tok/s.
ingest({{ now: 1003.5, decode_tps: 80.0, prefill_tps: 0, instances: {{ a: {{ tps: 80.0, at: 1003.5 }} }} }});
drawChannelSpark(live.decode, lineEl, areaEl, 1003.5);
const finalSegs = lineEl.d.slice(1).split(' L');
const finalY = Number(finalSegs[finalSegs.length - 1].split(',')[1]);
console.log(JSON.stringify({{ tipYs, finalCount: live.decode.history.length, finalY, finalEma: live.decode.ema }}));
"""
        proc = subprocess.run([node, '-e', harness], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout)
        # History must contain ONLY real pushed samples (2 before third push, 3 after) — zero fabricated points!
        for sample in out['tipYs']:
            self.assertEqual(sample['count'], 2)
            self.assertEqual(sample['ema'], 80.0)
            # In SVG coordinates (y=76 is zero, y=6 is top), tip Y must NEVER move down toward 76 between updates!
            self.assertLess(sample['lastY'], 25.0)
        self.assertEqual(out['finalCount'], 3)
        self.assertEqual(out['finalEma'], 80.0)
        self.assertLess(out['finalY'], 25.0)
