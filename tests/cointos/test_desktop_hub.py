"""Opt in under Xvfb with HUB_TEST_XVFB=1. All network operations are fixtures."""
import os
import time

import pytest

from cointos import hub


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
              [('a', 'Alpha', None), ('job', 'Nested task', 'a'), ('b', 'Beta', None)]]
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
        assert list(window.rows) == [None, 'a', 'b', 'job']
        window.search.set_text('NESTED')
        wait(lambda: not window.rows['a'][0].get_visible())
        assert window.rows['job'][0].get_visible()
        window.rows['job'][0].emit('clicked')
        assert 'Archived' in window.live.get_text()
        window.buffer.set_text('draft')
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
        window.select('job')
        assert not window.bubbles and window.text() == 'draft'
        window.send_button.emit('clicked')
        wait(lambda: not window.busy)
        assert 'unknown' in window.status.get_text() and window.text() == 'draft'
        window.send_button.emit('clicked')
        wait(lambda: not window.busy)
        assert len(sent) == 2 and sent[0] == sent[1] and sent[0]['to'] == 'job'
        assert window.text() == '' and 'delivery unconfirmed' in window.status.get_text()
        window.receive('removed', None)
        assert window.target is None and not window.composer.get_visible()
        assert 'job' not in window.rows
    finally:
        window.close()
        Gtk.StyleContext.remove_provider_for_display(display, css)
