"""Opt in under Xvfb with HUB_TEST_XVFB=1. All network operations are fixtures."""
import os
import time

import pytest

from cointos import hub


def test_terminal_markup_and_tool_summaries():
    markup = hub.markdown('# Title\n- **one** `two`\n```\n<i> & **literal**\n```')
    assert 'Title</b>' in markup and '•' in markup and '<b>one</b>' in markup
    assert '&lt;i&gt; &amp; **literal**' in markup and '<i>' not in markup
    summary = hub.tool_summary(dict(name='shell', status='failed', input='{"command":"echo <test>"}'))
    assert '✗' in summary and '$' in summary and 'echo &lt;test&gt;' in summary


@pytest.mark.skipif(os.environ.get('HUB_TEST_XVFB') != '1', reason='requires private Xvfb')
def test_native_transcript(monkeypatch):
    Hub = hub.window_type()
    from gi.repository import GLib, Pango

    Pango.parse_markup(hub.markdown('# Heading\n> quote\n- **bold** `&`'), -1, '\0')

    def wait(condition):
        end = time.monotonic() + 4
        while not condition():
            assert time.monotonic() < end
            GLib.MainContext.default().iteration(False)
            time.sleep(.002)

    sent, tails = [], []
    agents = [dict(id=i, name=i, title=i, state='active', parent=None) for i in 'ab']

    def request(path, body=None):
        if path == 'data?fresh=1':
            return dict(identities=[], schedules=[])
        if path == 'chat/agents':
            return agents
        if path == 'chat/messages':
            sent.append(body)
            return dict(accepted=True, id='sent')
        if path == 'transcript/data?to=b':
            return dict(execution='new', before=0, total=0, messages=[])
        if path == 'transcript/data?to=a&before=20':
            start, end = 0, 20
        else:
            assert path == 'transcript/data?to=a'
            tails.append(path)
            start, end = 20, 50
        messages = [dict(index=i, role='user', parts=[dict(type='text', text=f'<{i}>\nhello')])
                    for i in range(start, end)]
        if end == 50:
            messages[-1].update(role='assistant', parts=[
                dict(type='reasoning', text='thought'),
                dict(type='tool', name='shell', status='completed', input={'command': 'demo'},
                     output=[dict(text='result\n' * 12 + 'last')]),
                dict(type='text', text='**done**' if len(tails) > 1 else 'par')])
        return dict(execution='old', before=start, total=50, messages=messages)

    monkeypatch.setattr(hub, 'request', request)
    monkeypatch.setattr(hub.ChatStream, 'read', lambda *_: None)
    window = Hub(None)
    window.present()
    try:
        wait(lambda: not window.busy)
        window.select('a')
        window.buffer.set_text('draft')
        pane = window.transcript
        window.pages.set_visible_child(pane)
        wait(lambda: pane.adj.get_value() > 1000)
        row = pane.rows[49][0]
        assert pane.rows[20][0].get_first_child().get_text() == 'you'
        assert row.get_last_child().get_text() == 'par'
        tool = row.get_first_child().get_next_sibling()
        assert tool.toggle.get_child().get_text() == '✓ $ demo'
        assert tool.get_last_child().get_lines() == 6
        assert 'last' not in tool.get_last_child().get_text()
        tool.toggle.set_active(True)
        assert not pane.live.get_active()
        assert 'last' in tool.get_last_child().get_text() and 'command' in tool.get_last_child().get_text()
        pane.live.set_active(True)
        wait(lambda: row.get_last_child().get_text() == 'done')
        assert tool.toggle.get_active() and tool.get_parent() == row
        pane.adj.set_value(50)
        assert not pane.live.get_active()
        offset = pane.adj.get_upper() - 50
        pane.older.emit('clicked')
        wait(lambda: len(pane.rows) == 50 and pane.adj.get_value() > 100)
        assert abs(pane.adj.get_upper() - pane.adj.get_value() - offset) < 2
        assert pane.feed.get_first_child() == pane.rows[0][0]
        assert not pane.live.get_active()
        pane.live.set_active(True)
        wait(lambda: len(tails) >= 3 and not pane.pending)
        assert len(pane.rows) == 50
        window.pages.set_visible_child(window.chat)
        assert not pane.timer and not pane.target and window.text() == 'draft'
        window.pages.set_visible_child(pane)
        wait(lambda: pane.execution == 'old')
        window.send_button.emit('clicked')
        wait(lambda: not window.busy)
        assert sent[0]['to'] == 'a' and sent[0]['text'] == 'draft'
        window.select('a')
        stale = pane.pending
        window.select('b')
        wait(lambda: pane.execution == 'new')
        stale(request('transcript/data?to=a'), None)
        assert not pane.rows and pane.execution == 'new'
        window.select(None)
        assert not pane.timer and not pane.target and window.pages.get_visible_child() == window.chat
    finally:
        window.close()


@pytest.mark.skipif(os.environ.get('HUB_TEST_XVFB') != '1', reason='requires private Xvfb')
def test_overview_calendar_and_home_coins(monkeypatch):
    Hub = hub.window_type()
    from gi.repository import GLib, Gtk

    def wait(condition):
        end = time.monotonic() + 4
        while not condition():
            assert time.monotonic() < end
            GLib.MainContext.default().iteration(False)
            time.sleep(.002)

    agents = [dict(id='a', title='Alpha purpose', name='a', state='active', archived=False,
                   temporary=False, parent=None),
              dict(id='job', title='Dead child', name='Job', state='stopped', archived=True,
                   temporary=True, parent='a')]
    summary = dict(
        identities=[dict(id='a', actual_phase='idle', desired_phase='active', backend='local',
                         context=dict(used=25, limit=100, threshold=.75), active_children=1,
                         refreshing_context=False, last_active=1000.0,
                         station_grants=dict(directory='/work/a'),
                         counts=dict(pending_deliveries=0))],
        telemetry=dict(host=dict(gpu_busy_percent=42, ram_available_bytes=4 << 30),
                       local_generation=dict(tps=12.5)),
        local_models=dict(local='Model-X'),
        children=dict(items=[dict(id='job', parent='a', title='Running child', actual_phase='running')]),
        schedules=[dict(id='s1', owner_id='a', purpose='Daily check', label='Daily at 4:00am',
                        enabled=True, finished=False, next_due=1798909200.0),
                   dict(id='s2', owner_id='a', purpose='Old check', label='One-time',
                        enabled=False, finished=False, next_due=1798900000.0)])

    def request(path, body=None):
        assert path == 'data?fresh=1' or path == 'chat/agents', path
        return summary if path == 'data?fresh=1' else agents

    monkeypatch.setattr(hub, 'request', request)
    monkeypatch.setattr(hub.ChatStream, 'read', lambda *_: None)
    window = Hub(None)
    window.present()
    try:
        wait(lambda: not window.busy)
        assert list(window.rows) == ['a']
        assert window.home.get_visible() and not window.pages.get_visible()

        def texts(widget):
            found = []
            if isinstance(widget, Gtk.Label):
                found.append(widget.get_text())
            child = widget.get_first_child()
            while child:
                found.extend(texts(child))
                child = child.get_next_sibling()
            return found

        home = ' '.join(texts(window.home))
        assert '42%' in home and '12.5 tok/s' in home and 'Coins' in home
        window.rows['a'][0].emit('clicked')
        window.pages.set_visible_child(window.overview)
        overview = ' '.join(texts(window.overview))
        assert 'Context 25%' in overview and '25 / 100 tokens' in overview
        assert 'Model: Model-X' in overview and 'State: Running' in overview
        assert 'Active children' in overview and 'Running child' in overview
        window.pages.set_visible_child(window.calendar)
        calendar = ' '.join(texts(window.calendar))
        assert 'Daily check' in calendar and 'Daily at 4:00am' in calendar
        assert 'Old check' not in calendar
    finally:
        window.close()


@pytest.mark.skipif(os.environ.get('HUB_TEST_XVFB') != '1', reason='requires private Xvfb')
def test_native_conversations(monkeypatch):
    Hub = hub.window_type()
    from gi.repository import Gdk, Gtk, GLib

    css = Gtk.CssProvider()
    errors = []
    css.connect('parsing-error', lambda _, section, error: errors.append(str(error)))
    hub.load_style(css)
    assert not errors
    display = Gdk.Display.get_default()
    Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    agents = [dict(id=key, title=title, name=key, state='paused', temporary=bool(parent),
                   archived=bool(parent), parent=parent) for key, title, parent in
              [('a', 'Alpha', None), ('b', 'Beta', None), ('job', 'Nested task', 'a')]]
    agents[-1]['archived'] = True
    sent = []

    def request(path, body=None):
        if path == 'data?fresh=1':
            return dict(identities=[], schedules=[])
        if path == 'chat/agents':
            return agents
        assert path == 'chat/messages'
        sent.append(body)
        if len(sent) == 1:
            raise TimeoutError
        return dict(accepted=True, id='fixture')

    def wait(condition):
        end = time.monotonic() + 4
        while not condition():
            assert time.monotonic() < end
            GLib.MainContext.default().iteration(False)
            time.sleep(0.001)

    def message(i):
        return dict(id=str(i), seq=i, at=i, publisher='a' if i % 2 else 'mailbox:dashboard-chat',
                    recipient='b', text=f'<literal & {i}>\nsecond line')

    monkeypatch.setattr(hub, 'request', request)
    monkeypatch.setattr(hub.ChatStream, 'read', lambda *_: None)
    window = Hub(None)
    window.present()
    try:
        wait(lambda: not window.busy)
        assert list(window.rows) == ['a', 'b']
        window.search.set_text('BETA')
        wait(lambda: not window.rows['a'][0].get_visible())
        assert window.rows['b'][0].get_visible()
        window.rows['b'][0].emit('clicked')
        assert window.heading.get_text() == 'B'
        window.buffer.set_text('draft-b')
        window.search.set_text('')
        wait(lambda: window.rows['a'][0].get_visible())
        window.rows['a'][0].emit('clicked')
        assert window.text() == ''
        window.receive('message', dict(reset=True, agents=agents, messages=[message(i) for i in range(100)]))
        assert window.rows['a'][0].has_css_class('selected-chat')
        assert window.bubbles['0'][0].get_halign() == Gtk.Align.END
        assert window.bubbles['0'][0].has_css_class('outgoing')
        first = window.bubbles['1'][0]
        assert first.get_halign() == Gtk.Align.START
        assert first.has_css_class('incoming')
        assert first.get_last_child().get_text() == message(1)['text']
        adj = window.scroll.get_vadjustment()
        wait(lambda: adj.get_value() > 1000)
        adj.set_value(0)
        window.receive('message', dict(reset=False, messages=[message(100), message(99)]))
        assert len(window.bubbles) == 100 and '0' not in window.bubbles
        assert window.bubbles['1'][0] is first
        assert window.unread == 1 and window.more.get_visible()
        window.more.emit('clicked')
        assert window.follow and window.unread == 0
        window.buffer.set_text('draft-a')
        window.rows['b'][0].emit('clicked')
        assert window.text() == 'draft-b'
        window.rows['a'][0].emit('clicked')
        assert window.text() == 'draft-a'
        window.send_button.emit('clicked')
        wait(lambda: not window.busy)
        assert 'unknown' in window.status.get_text() and window.text() == 'draft-a'
        window.send_button.emit('clicked')
        wait(lambda: not window.busy)
        assert len(sent) == 2 and sent[0] == sent[1] and sent[0]['to'] == 'a'
        assert window.text() == '' and 'delivery unconfirmed' in window.status.get_text()
        window.receive('removed', None)
        assert window.target is None and not window.composer.get_visible()
        assert 'a' not in window.rows and not window.pages.get_visible() and window.home.get_visible()
    finally:
        window.close()
        Gtk.StyleContext.remove_provider_for_display(display, css)
