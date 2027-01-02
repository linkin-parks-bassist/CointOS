import asyncio
import json
import math
import tempfile
import unittest
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer

from cointos_scheduler import service, throughput


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def feed(meter, clock, owner, rate, seconds, step=0.05):
    """Stream tokens at `rate` per second for `seconds`, one frame every `step` seconds."""
    carry = 0.0
    for _ in range(round(seconds / step)):
        clock.now += step
        carry += rate * step
        whole = int(carry)
        if whole:
            meter.record(owner, whole)
            carry -= whole


class MeterTests(unittest.TestCase):
    def test_steady_stream_settles_at_its_rate(self):
        clock = Clock()
        meter = throughput.Meter(2.0, clock=clock)
        feed(meter, clock, 'a', 55.0, 20.0)
        self.assertAlmostEqual(meter.rates()['total_tps'], 55.0, delta=2.0)

    def test_time_sliced_instances_share_the_gpu_rate(self):
        clock = Clock()
        meter = throughput.Meter(2.0, clock=clock)
        for _ in range(6):  # 55 tok/s GPU alternating between two agents in 5 s slices
            feed(meter, clock, 'a', 55.0, 5.0)
            feed(meter, clock, 'b', 55.0, 5.0)
        rates = meter.rates()
        self.assertAlmostEqual(rates['total_tps'], 55.0, delta=2.5)
        self.assertAlmostEqual(sum(rates['instances'].values()), rates['total_tps'])
        self.assertGreater(rates['instances']['b'], rates['instances']['a'])

    def test_rate_decays_towards_zero_without_updates(self):
        clock = Clock()
        meter = throughput.Meter(2.0, clock=clock)
        feed(meter, clock, 'a', 50.0, 10.0)
        before = meter.rates()['total_tps']
        clock.now += 2.0
        self.assertAlmostEqual(meter.rates()['total_tps'], before * math.exp(-1), delta=0.5)
        clock.now += 60.0
        self.assertEqual(meter.rates()['instances'], {})
        self.assertEqual(meter.rates()['total_tps'], 0)

    def test_state_is_decayable_by_readers(self):
        clock = Clock()
        meter = throughput.Meter(2.0, clock=clock)
        meter.record('a', 10)
        state = meter.state()
        self.assertEqual(state['tau_seconds'], 2.0)
        self.assertEqual(state['instances'], {'a': {'tokens': 10.0, 'at': 1000.0}})
        meter.record('', 5)
        meter.record('a', 0)
        meter.record('a', True)
        self.assertEqual(meter.state()['instances'], {'a': {'tokens': 10.0, 'at': 1000.0}})

    def test_invalid_tau_warns_and_retains_default(self):
        import io
        from contextlib import redirect_stderr
        for tau in (0, -1, float('nan'), 'x'):
            buf = io.StringIO()
            with redirect_stderr(buf):
                meter = throughput.Meter(tau)
            self.assertEqual(meter.tau, throughput.DEFAULT_TAU_SECONDS)
            self.assertIn('ignoring unusable tau_seconds', buf.getvalue())

    def test_prefill_channel_records_progress_decays_and_clears_on_decode(self):
        clock = Clock()
        meter = throughput.Meter(2.0, clock=clock)
        meter.record_prefill('a', 512, position=1024, total=4096)
        st = meter.state()
        self.assertEqual(st['prefill']['a']['tokens'], 512.0)
        self.assertEqual(st['prefill']['a']['position'], 1024)
        self.assertEqual(st['prefill']['a']['total'], 4096)
        # Starting decode clears prefill progress for that owner.
        clock.now += 0.5
        meter.record('a', 16)
        st2 = meter.state()
        self.assertNotIn('position', st2['prefill']['a'])
        # After sufficient idle time, prefill accumulator prunes cleanly.
        clock.now += 40.0
        self.assertNotIn('prefill', meter.state())

    def test_continuous_one_pole_ema_decays_naturally_toward_zero_when_idle(self):
        clock = Clock()
        meter = throughput.Meter(2.0, clock=clock)
        feed(meter, clock, 'a', 85.0, 12.0)
        before = meter.rates()['decode_tps']
        self.assertAlmostEqual(before, 85.0, delta=3.0)

        # After one tau (2s) of idle, decode_tps decays by exp(-1) — never held/pinned.
        clock.now += 2.0
        self.assertAlmostEqual(meter.rates()['decode_tps'], before * math.exp(-1), delta=0.5)

        # After extended idle, decode_tps decays cleanly to 0.
        clock.now += 60.0
        self.assertEqual(meter.rates()['decode_tps'], 0.0)
        self.assertEqual(meter.rates()['prefill_tps'], 0.0)

    def test_explicit_phase_flags_track_prefill_decode_and_idle(self):
        clock = Clock()
        meter = throughput.Meter(2.0, clock=clock)
        self.assertFalse(meter.state()['decoding'])
        self.assertFalse(meter.state()['prefilling'])
        meter.set_phase('a', 'prefill')
        self.assertTrue(meter.state()['prefilling'])
        self.assertFalse(meter.state()['decoding'])
        meter.set_phase('a', 'decode')
        self.assertFalse(meter.state()['prefilling'])
        self.assertTrue(meter.state()['decoding'])
        meter.set_phase('a', None)
        self.assertFalse(meter.state()['prefilling'])
        self.assertFalse(meter.state()['decoding'])

    def test_prefill_uses_continuous_token_ema_same_as_decode(self):
        clock = Clock()
        meter = throughput.Meter(3.0, clock=clock)
        meter.record_prefill('a', 1024, seconds=1.0, position=1024, total=8192)
        self.assertAlmostEqual(meter.rates()['prefill_tps'], 1024.0 / 3.0, delta=0.5)
        self.assertAlmostEqual(meter.state()['prefill_tps'], 1024.0 / 3.0, delta=0.5)


class SinkTests(unittest.IsolatedAsyncioTestCase):
    async def test_bound_owner_receives_tokens_observed_in_worker_threads(self):
        clock = Clock()
        meter = throughput.Meter(2.0, clock=clock)
        throughput.observe(7)  # no sink bound: ignored
        listener = meter.listen()
        token = throughput.bind(meter, 'inst-a')
        try:
            await asyncio.to_thread(throughput.observe, 12)
        finally:
            throughput.unbind(token)
        await asyncio.wait_for(listener[1].wait(), 1.0)
        meter.unlisten(listener)
        throughput.observe(3)
        self.assertEqual(meter.state()['instances'], {'inst-a': {'tokens': 12.0, 'at': 1000.0}})


async def next_data(response):
    while True:
        line = await asyncio.wait_for(response.content.readline(), 1.0)
        if line.startswith(b'data: '):
            return json.loads(line[6:])


async def next_event(response):
    name = 'message'
    while True:
        line = (await asyncio.wait_for(response.content.readline(), 1.0)).decode().rstrip('\r\n')
        if line.startswith('event: '):
            name = line[7:]
        elif line.startswith('data: '):
            return name, json.loads(line[6:])


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_restart_bypasses_token_coalescing(self):
        # Amplify the delay so the test does not rely on millisecond timing.
        with tempfile.TemporaryDirectory() as root, patch.object(service, 'THROUGHPUT_PUSH_INTERVAL', 5):
            app = service.application(root, {'backends': {}}, 'http://127.0.0.1')
            meter = app['service']['throughput']
            async with TestClient(TestServer(app)) as client:
                response = await client.get('/telemetry/stream', headers={'Authorization': 'Bearer ' + app['service']['token']})
                await next_data(response)
                meter.set_phase('job', 'prefill')
                self.assertTrue((await next_data(response))['prefilling'])
                meter.record_prefill('job', 4096, seconds=2.4)
                meter.set_phase('job', None)
                idle = await next_data(response)
                self.assertFalse(idle['prefilling'])
                meter.set_phase('job', 'prefill')
                resumed = await next_data(response)
                self.assertTrue(resumed['prefilling'])
                self.assertEqual(resumed['prefill_reading'], 4096 / 2.4)
                meter.set_phase('job', 'decode')
                self.assertTrue((await next_data(response))['decoding'])
                response.close()

    @pytest.mark.slow  # Waits out the stream's deliberate 0.25s activity-wake debounce before the event arrives.
    async def test_stream_pushes_activity_wake_on_tracker_change(self):
        with tempfile.TemporaryDirectory() as root:
            app = service.application(root, {'backends': {}}, 'http://127.0.0.1')
            async with TestClient(TestServer(app)) as client:
                response = await client.get('/telemetry/stream',
                                            headers={'Authorization': 'Bearer ' + app['service']['token']})
                await next_data(response)
                app['service']['activity'].apply('inst-a', 'ses-1', {
                    'type': 'session.execution.started', 'data': {'sessionID': 'ses-1'},
                })
                self.assertEqual(await next_event(response), ('activity', {}))
                response.close()

    async def test_stream_pushes_state_when_tokens_arrive_and_requires_the_token(self):
        with tempfile.TemporaryDirectory() as root, patch.object(service, 'THROUGHPUT_PUSH_INTERVAL', 0):
            app = service.application(root, {'backends': {}}, 'http://127.0.0.1')
            meter = app['service']['throughput']
            async with TestClient(TestServer(app)) as client:
                denied = await client.get('/telemetry/stream')
                self.assertEqual(denied.status, 401)
                response = await client.get('/telemetry/stream', headers={'Authorization': 'Bearer ' + app['service']['token']})
                self.assertEqual(response.headers['Content-Type'], 'text/event-stream')
                first = await next_data(response)
                self.assertEqual((first['tau_seconds'], first['instances']), (throughput.DEFAULT_TAU_SECONDS, {}))
                meter.record('inst-a', 7)
                pushed = await next_data(response)
                self.assertEqual(pushed['instances']['inst-a']['tokens'], 7.0)
                response.close()
                telemetry = await client.get('/telemetry', headers={'Authorization': 'Bearer ' + app['service']['token']})
                rates = (await telemetry.json())['throughput']
                self.assertGreater(rates['instances']['inst-a'], 0)
                self.assertAlmostEqual(rates['total_tps'], rates['instances']['inst-a'])


if __name__ == '__main__':
    unittest.main()


def test_raw_readings_are_independent_of_phase_and_smoothed_rates():
    clock = Clock()
    meter = throughput.Meter(3.0, clock=clock)
    meter.set_phase('probe', 'prefill')
    for _ in range(120):
        clock.now += 0.125
        meter.record_prefill('probe', 32, seconds=0.125)
    meter.set_phase('probe', None)
    assert not meter.state()['prefilling']
    assert meter.state()['prefill_reading'] == 256
    assert abs(meter.rates()['prefill_tps'] - 256) < 10.0
    meter.set_phase('probe', 'decode')
    clock.now += 0.125
    meter.record('probe', 6)
    assert meter.state()['decode_reading'] == 48
    assert not meter.state()['prefilling']


def test_layer_samples_move_the_graph_without_counting_uncommitted_tokens():
    clock = Clock()
    meter = throughput.Meter(clock=clock)
    token = throughput.bind(meter, 'job')
    try:
        throughput.phase('prefill')
        for rate in (850, 930, 880):
            clock.now += .1
            throughput.observe_prefill_sample(rate)
            state = meter.state()
            assert state['prefill_reading'] == rate
            assert state['prefill']['job']['at'] == clock.now
            assert meter.rates()['prefill_tps'] == 0
        throughput.observe_prefill(256, seconds=.32, position=256, total=2048)
        assert abs(meter.rates()['prefill_tps'] - 256 / meter.tau) < 0.01
        clock.now += .1
        before = meter.rates()
        throughput.observe_prefill_sample(950)
        assert meter.rates() == before
        throughput.phase(None)
        throughput.observe_prefill_sample(1200)
        assert not meter.state()['prefilling']
        assert meter.state()['prefill_reading'] == 800
    finally:
        throughput.unbind(token)


def test_single_gpu_phase_authority_prevents_simultaneous_prefill_and_decode():
    from cointos_scheduler import inference_control
    clock = Clock()
    meter = throughput.Meter(clock=clock)
    meter.set_phase('cointelamateur', 'decode')
    svc = {
        'throughput': meter,
        'pools': {
            'local': {
                'j1': {
                    'owner': 'cointelprofessional',
                    'native': {'prompt': [1] * 1000, 'generated': [], 'prefill_position': 500},
                    'native_metrics': {'phase': 'prefill', 'prefill_chunk_tps': 600.0},
                    'step_observation': {'stage': 'prefill'},
                },
                'j2': {
                    'owner': 'cointelamateur',
                    'native': {'prompt': [1] * 200, 'generated': [2, 3, 4]},
                    'native_metrics': {'phase': 'decode'},
                    'step_observation': {'stage': 'think'},
                },
            }
        },
        'request_metrics': {},
        'config': {
            'backends': {},
            'slice_seconds': 2.0, 'native_decode_chunk': 128, 'native_prefill_chunk': 1024,
            'native_pause_poll_seconds': 0.25, 'native_control_timeout': 30.0,
        },
    }
    snap = inference_control.snapshot(svc)
    pro = snap['instances']['cointelprofessional']
    ama = snap['instances']['cointelamateur']
    # Only cointelamateur holds the GPU slice right now:
    assert ama['decoding'] == 1 and ama['executing'] == 1 and ama['reading'] == 0
    # cointelprofessional is queued between slices, NOT simultaneously prefilling, yet keeps progress:
    assert pro['reading'] == 0 and pro['executing'] == 0 and pro['queued'] == 1
    assert pro['prefill_position'] == 500 and pro['prefill_pct'] == 50.0
