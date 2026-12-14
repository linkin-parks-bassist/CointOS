import asyncio
from unittest.mock import patch

from cointos_scheduler import control_socket, inference_control, metrics


def test_dispatch_and_native_phase_before_first_receipt():
    observation = {'timing':{}}
    job = {'owner':'probe','native':None,'step_observation':observation}
    service = {'config':{'backends':{},'slice_seconds':5},'pools':{'local':{'req':job}}}

    def status():
        return inference_control.snapshot(service)['instances']['probe']
    assert status()['queued'] == 1

    def native(config,op,**kwargs):
        row = status()
        assert row['running']==1 and row['queued']==0
        assert row['reading']==int(op=='prefill')
        assert row['decoding']==int(op=='think')
        return {}
    async def run():
        token=control_socket.step_observation.set(observation)
        try:
            for op in ('select','prefill','think','save'):
                await asyncio.to_thread(control_socket.call,{},op)
        finally:
            control_socket.step_observation.reset(token)
    with patch.object(control_socket,'_call',native):
        asyncio.run(run())
    result=metrics._summary({'step_seconds':{**observation['timing'],'prompt':'private'}})
    assert set(result['step_seconds'])=={'prefill','select','think','save'}
    assert all(v>=0 for v in result['step_seconds'].values())


def test_resident_tiles_keep_guard_without_disk_save():
    config = dict(namespace='test', model='Qwen4-35B-A3B-Q4_K_M',
                  snapshots=True, prefix_selection=True, resident_guards=True, prefill_progress_tokens=64)
    state = dict(engine_identity='test', reader={}, prompt=list(range(600)),
                 generated=[], prompt_guard=400)
    held = []
    receipts = []

    def native(config, op, **kwargs):
        if op == 'info':
            return dict(identity='test', resident_switch=True, prompt_guard=True,
                        resident_history=True, snapshot_checkouts=True)
        if op == 'select':
            return {'tokens': held.copy()}
        assert op == 'prefill'
        size = len(kwargs['tokens']) - len(held)
        held[:] = kwargs['tokens']
        receipts.append((size, kwargs['keep_prefix']))
        return dict(position=len(held), prefill_tokens=size, prefill_seconds=size / 384)

    with patch.object(control_socket, 'call', native), \
         patch.object(control_socket, 'restore_prefix', return_value=None), \
         patch.object(control_socket, 'checkpoint') as save:
        for _ in range(2):
            control_socket.step(config, 'probe', {}, state)
        save.assert_not_called()
    assert receipts[:2] == [(64, False), (64, False)]
    assert sum(size for size, _ in receipts) == state['prefill_tokens'] == 600
    pos = 0
    for size, guard in receipts:
        pos += size
        assert guard == (pos == 400)
    assert sum(guard for _, guard in receipts) == 1
