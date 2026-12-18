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
    from gi.repository import Gdk, GLib, Gtk, Pango

    window = Gtk.Window(type=Gtk.WindowType.POPUP)
    window.set_accept_focus(False)
    window.set_focus_on_map(False)
    window.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
    window.set_visual(window.get_screen().get_rgba_visual())
    window.set_app_paintable(True)
    window.connect('realize', lambda w: w.input_shape_combine_region(cairo.Region()))
    window.set_resizable(False)
    strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    strip.set_name('voice-strip')
    status_label = Gtk.Label()
    draft_label = Gtk.Label()
    continuation = Gtk.Label()
    for label in (status_label, draft_label, continuation):
        label.set_single_line_mode(True)
        label.set_ellipsize(Pango.EllipsizeMode.START)
        label.set_width_chars(1)
        label.set_max_width_chars(1)
        label.set_xalign(0)
    status_label.set_valign(Gtk.Align.START)
    drafts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    drafts.set_name('draft')
    drafts.pack_start(draft_label, False, False, 0)
    drafts.pack_start(continuation, False, False, 0)
    continuation.set_no_show_all(True)
    strip.pack_start(status_label, False, False, 0)
    strip.pack_start(drafts, True, True, 0)
    window.add(strip)
    css = Gtk.CssProvider()
    css.load_from_data(b"""
        window { background: transparent; }
        #voice-strip {
            background-color: rgba(9, 52, 155, 0.74);
            border: 1px solid rgba(172, 224, 255, 0.40);
            border-radius: 18px;
            padding: 0 14px;
        }
        label { color: white; font: 600 13px Sans; min-height: 34px; }
        #draft label { font: 15px Sans; }
        #draft {
            margin-left: 13px;
            padding-left: 13px;
            border-left: 1px solid rgba(218, 244, 255, 0.40);
        }
    """)
    Gtk.StyleContext.add_provider_for_screen(window.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    # Translate the strip as one unit around the work area midpoint.
    display = window.get_display()
    monitor = display.get_primary_monitor() or display.get_monitor(0)
    area = monitor.get_workarea()
    width = min(1200, area.width - 48)
    status_width = min(362, width // 2)
    status_label.set_size_request(status_width, -1)
    extent = 0
    status_label.set_ellipsize(Pango.EllipsizeMode.END)
    def center(w, rect):
        w.move(area.x + (area.width - rect.width) // 2, area.y + area.height - 88)
    window.connect('size-allocate', center)
    timer = None
    def hide():
        nonlocal timer
        timer = None
        window.hide()
        draft_label.set_text("")
        continuation.set_text("")
        status_label.set_text("")
        return False
    def update(state, message):
        nonlocal timer, extent
        if timer:
            GLib.source_remove(timer)
            timer = None
        color = {'error':'#ffb6a8', 'ready':'#ffe491', 'off':'#c7dfff'}.get(state,'#65d6ff')
        status, _, draft = message.partition("\n")
        if state == 'error':
            status, draft = 'Voice off', status.split(' · ', 1)[-1]
        status_label.set_markup(f'<span foreground="{color}">●</span>  {GLib.markup_escape_text(status)}')
        if state == 'ready' or not window.get_visible():
            extent = 0
            continuation.hide()
        draft = ' '.join(draft.splitlines())
        layout = draft_label.create_pango_layout(draft)
        fixed = status_width + 62
        required = fixed + layout.get_pixel_size()[0]
        extent = min(width, max(extent, required))
        strip.set_size_request(extent, 36)
        if required > width:
            layout.set_width(max(1, width - fixed) * Pango.SCALE)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            end = layout.get_line_readonly(0).length
            raw = draft.encode()
            draft_label.set_text(raw[:end].decode().rstrip())
            continuation.set_text(raw[end:].decode().lstrip())
            continuation.show()
        else:
            draft_label.set_text(draft)
            continuation.set_text('')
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
