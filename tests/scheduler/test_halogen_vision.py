from cointos_scheduler.service import _backend_for_messages, pool_name


def test_visual_tool_turn_uses_chat_with_same_admission_pool():
    backend = dict(mode='step', location='local', model='Qwen3.8-Flash-Next-Halogen',
                   url='http://localhost:8731', pool='local-gpu')
    messages = [{'role': 'tool', 'content': [{'type': 'text', 'text': 'read'},
                 {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,fixture'}}]}]
    visual = _backend_for_messages(backend, 'local', messages)
    assert visual == {**backend, 'mode': 'request', 'url': 'http://localhost:8731/v1'}
    assert backend['mode'] == 'step'
    messages[0]['content'].pop()
    assert _backend_for_messages(backend, 'local', messages) is backend


def test_visual_routing_preserves_implicit_pool_and_other_models():
    backend = dict(mode='step', location='local', model='Qwen3.8-Flash-Next-Halogen',
                   url='http://localhost:8731/v1/')
    messages = [{'role': 'user', 'content': [{'type': 'image_url'}]}]
    visual = _backend_for_messages(backend, 'local', messages)
    assert visual['pool'] == pool_name(backend, 'local')
    assert visual['url'] == 'http://localhost:8731/v1'
    for override in [dict(model='other'), dict(mode='request'), dict(location='hosted')]:
        other = {**backend, **override}
        assert _backend_for_messages(other, 'local', messages) is other
