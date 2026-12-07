from cointos_scheduler import context, worker


def test_native_station_orientation_requires_job_with_managed_knowledge(tmp_path):
    env = {'KT_CONFIG': str(tmp_path/'roots.json'), 'KT_ACTOR': 'generated',
           'KT_MCP_PROJECT_DIR': str(tmp_path/'personal')}
    station = {'directory': str(tmp_path), 'mcp': {'knowledgetrees': {'environment': env}}}
    job = {'lifetime': 'job', 'station': station, 'backend': 'fixture'}
    assert worker.station_orientation(job)['env'] == env
    for changes in ({'sandbox': {'mode': 'container'}}, {'knowledge': False}, {'mcp': {}}):
        assert worker.station_orientation({**job, 'station': {**station, **changes}}) is None
    assert worker.station_orientation({**job, 'lifetime': 'persistent'}) is None
    settings = worker.settings(job, 'http://fixture', 'generated',
                               {'backends': {'fixture': {'mode':'request'}}})
    assert any(p.endswith('native_context_plugin') for p in settings['plugins'])


def test_gateway_keeps_native_station_system_content():
    system = {'role':'system', 'content':'Generated station orientation'}
    user = {'role':'user', 'content':'Generated task'}
    packet = {'version':1, 'instructions':'Generated custom persona', 'preserve_native_history':True}
    projected = context.project({'messages':[system,user]}, {'text':user['content'],'context':packet})
    assert projected['messages'][:2] == [system, {'role':'system','content':packet['instructions']}]
