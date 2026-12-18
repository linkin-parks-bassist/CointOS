"""Non-focusing dictation status. Drafts travel through an anonymous pipe."""
import json
import os
from pathlib import Path
import subprocess
import threading

_lock = threading.Lock()
_process = None


def show(state, label):
    global _process
    with _lock:
        try:
            if _process is None or _process.poll() is not None:
                _process = subprocess.Popen(
                    ['/usr/bin/python3', str(Path(__file__))], stdin=subprocess.PIPE,
                    text=True, env=dict(os.environ, GDK_BACKEND='x11'))
            _process.stdin.write(json.dumps([state, label]) + '\n')
            _process.stdin.flush()
        except OSError:
            _process = None


def main():
    import sys
    import gi
    import cairo
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, GLib, Gtk

    window = Gtk.Window(type=Gtk.WindowType.POPUP)
    window.set_accept_focus(False)
    window.set_focus_on_map(False)
    window.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
    window.set_visual(window.get_screen().get_rgba_visual())
    window.set_app_paintable(True)
    window.connect('realize', lambda w: w.input_shape_combine_region(cairo.Region()))
    label = Gtk.Label()
    from gi.repository import Pango
    window.set_resizable(False)
    label.set_ellipsize(Pango.EllipsizeMode.END)
    label.set_width_chars(1)
    label.set_justify(Gtk.Justification.CENTER)
    window.add(label)
    css = Gtk.CssProvider()
    css.load_from_data(b'window {background: transparent;} label {background: #171b25; color: white; border-radius: 16px; padding: 9px 16px; font: bold 14px Sans;}')
    Gtk.StyleContext.add_provider_for_screen(window.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    def place(w, rect):
        monitor = w.get_display().get_primary_monitor() or w.get_display().get_monitor(0)
        area = monitor.get_workarea()
        w.move(area.x + (area.width - rect.width)//2, area.y + area.height - rect.height - 52)
    window.connect('size-allocate', place)
    timer = None
    def hide():
        nonlocal timer
        timer = None
        window.hide()
        label.set_text("")
        return False
    def update(state, message):
        nonlocal timer
        if timer:
            GLib.source_remove(timer)
            timer = None
        color = {'error':'#ff8279', 'ready':'#ffd875', 'off':'#b6c4dc'}.get(state,'#59e6a6')
        status, _, draft = message.partition("\n")
        monitor = window.get_display().get_primary_monitor() or window.get_display().get_monitor(0)
        width = min(540, monitor.get_workarea().width - 48)
        # Explicit lines keep the popup from retaining the narrow width of
        # the initial connecting label and growing vertically with each word.
        markup = f'<span foreground="{color}">●</span>  {GLib.markup_escape_text(status)}'
        if draft:
            layout = label.create_pango_layout(draft)
            layout.set_width((width - 40) * Pango.SCALE)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            data = draft.encode()
            lines = layout.get_lines_readonly()
            tail = [data[line.start_index:line.start_index + line.length].decode().strip()
                    for line in lines[-2:]]
            if len(lines) > 2:
                tail[0] = '…' + tail[0]
            body = GLib.markup_escape_text("\n".join(tail))
            markup += f'\n<span weight="normal" foreground="#d2dced">{body}</span>'
        label.set_size_request(width if draft else min(width, 380), -1)
        label.set_markup(markup)
        window.show_all()
        if state in ('error', 'off'):
            timer = GLib.timeout_add(4000 if state == 'error' else 1600, hide)
    def read():
        for line in sys.stdin:
            GLib.idle_add(update, *json.loads(line))
        GLib.idle_add(Gtk.main_quit)
    threading.Thread(target=read, daemon=True).start()
    Gtk.main()


if __name__ == '__main__':
    main()
