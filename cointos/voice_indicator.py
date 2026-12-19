"""Non-focusing dictation status. Drafts travel through an anonymous pipe."""
import json
import math
import select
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


class Envelope:
    """Map RMS amplitude to a smoothed meter with sample-time attack/release."""
    def __init__(self):
        self.value = 0.0

    @staticmethod
    def amplitude(rms):
        db = 20 * math.log10(max(1e-6, rms))
        return min(1.0, max(0.0, (db + 55) / 43))

    def step(self, rms, seconds):
        target = self.amplitude(rms)
        tau = 0.003 if target > self.value else 0.085
        self.value += (target - self.value) * -math.expm1(-seconds / tau)
        return round(100 * self.value)


def meter(value):
    # Never wait for the UI from the capture thread. A full pipe drops a frame.
    if not _lock.acquire(False):
        return
    try:
        if _process and _process.poll() is None:
            fd = _process.stdin.fileno()
            if select.select([], [fd], [], 0)[1]:
                os.write(fd, b'["level",%d]\n' % value)
    except OSError:
        pass
    finally:
        _lock.release()


def build_indicator():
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
    dot = Gtk.DrawingArea()
    dot.set_size_request(20, 34)
    dot.set_valign(Gtk.Align.START)
    dot.set_margin_end(5)
    level = 0.0
    mode = 'ready'

    def draw_dot(widget, cr):
        rgb = {'ready': (1, .84, .45), 'error': (1, .54, .5)}.get(mode, (.26, 1, .49))
        alpha = .15 + .85 * level if mode == 'live' else 1.0
        cr.set_source_rgba(*rgb, alpha)
        cr.arc(10, 17, 5, 0, math.tau)
        cr.fill()

    dot.connect('draw', draw_dot)
    strip.pack_start(dot, False, False, 0)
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
    strip.set_halign(Gtk.Align.CENTER)
    strip.set_valign(Gtk.Align.START)
    canvas = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    canvas.add(strip)
    window.add(canvas)
    css = Gtk.CssProvider()
    css.load_from_data(b"""
        window { background: transparent; }
        #voice-strip {
            background-color: rgba(4, 23, 59, 0.80);
            border: 1px solid rgba(127, 179, 234, 0.32);
            border-radius: 18px;
            padding: 0 12px 0 8px;
        }
        label { color: white; font: 500 14px "IBM Plex Sans"; min-height: 34px; }
        #draft label { font: 15px Sans; }
        #draft {
            margin-left: 9px;
            padding-left: 9px;
            border-left: 1px solid rgba(218, 244, 255, 0.40);
        }
    """)
    Gtk.StyleContext.add_provider_for_screen(window.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    # Center the strip inside a stationary transparent, click-through window.
    display = window.get_display()
    monitor = display.get_primary_monitor() or display.get_monitor(0)
    area = monitor.get_workarea()
    width = min(1200, area.width - 48)
    extent = 0
    status_label.set_ellipsize(Pango.EllipsizeMode.END)
    canvas.set_size_request(width, 70)
    window.move(area.x + (area.width - width) // 2, area.y + area.height - 88)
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
        nonlocal timer, extent, level, mode
        if state == 'level':
            if mode == 'live' and window.get_visible():
                level = message / 100
                dot.queue_draw()
            return False
        if timer:
            GLib.source_remove(timer)
            timer = None
        if state == 'off':
            return hide()
        if state == 'live' and not window.get_visible():
            return False  # Final decoding may finish after key release.
        if mode != state:
            mode, level = state, 0.0
            dot.queue_draw()
        status, _, draft = message.partition("\n")
        if state == 'error':
            status, draft = 'Voice off', status.split(' · ', 1)[-1]
        status_label.set_text(status)
        status_width = min(138, width // 2, status_label.create_pango_layout(status).get_pixel_size()[0] + 2)
        status_label.set_size_request(status_width, -1)
        if state == 'ready' or not window.get_visible():
            extent = 0
            continuation.hide()
        draft = ' '.join(draft.splitlines())
        layout = draft_label.create_pango_layout(draft)
        fixed = status_width + 70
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
        if not window.get_visible():
            window.move(area.x + (area.width - width) // 2, area.y + area.height - 88)
        window.show_all()
        if state == 'error':
            timer = GLib.timeout_add(4000, hide)
    return window, update


def main():
    import sys
    window, update = build_indicator()
    from gi.repository import GLib, Gtk

    def read():
        for line in sys.stdin:
            GLib.idle_add(update, *json.loads(line))
        GLib.idle_add(Gtk.main_quit)
    threading.Thread(target=read, daemon=True).start()
    Gtk.main()


if __name__ == '__main__':
    main()
